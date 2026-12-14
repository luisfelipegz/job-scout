"""Daily expansion tests use local synthetic boards only."""

import argparse
import sqlite3
from collections import Counter
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from threading import Barrier, Lock
from unittest.mock import patch

import httpx
import pytest

from job_scout import registry, storage
from job_scout.config import Company
from job_scout.daily import Settings, daily, load_settings
from job_scout.discovery import broaden, tags
from job_scout.filtering import evaluate
from job_scout.models import FetchResult, JobPosting
from job_scout.preferences import CATEGORIES, Search
from job_scout.providers import PROVIDERS
from job_scout.providers.common import DailyClient, request
from job_scout.retrieval import Pacer, retrieve

ROOT = Path(__file__).parents[1] / "examples"
A = Company("Example", "lab", "lever")
B = Company("Example", "lab", "ashby")
JOB = JobPosting(
    "lever",
    "lab",
    "1",
    "Example",
    "Research Scientist",
    "https://jobs.lever.co/lab/1",
    "Boston, MA",
    "PhD. Research in machine learning, optimization, data analysis. Python, SQL, NumPy and PyTorch.",
)
OTHER = replace(JOB, source="ashby", url="https://jobs.ashbyhq.com/lab/1")


@pytest.fixture
def settings() -> Settings:
    return load_settings(
        argparse.Namespace(
            profile=ROOT / "profile.example.toml",
            search=ROOT / "search.example.toml",
            priority=None,
        )
    )


def feed(*jobs: JobPosting) -> FetchResult:
    return FetchResult(jobs, "complete", len(jobs), 0)


def test_tags_and_category_recovery() -> None:
    job = replace(
        JOB,
        title="Research Scientist, Materials Characterization",
        description="Develop Monte Carlo simulations and conduct statistical analysis.",
    )
    assert {"research", "instrumentation", "modeling", "statistics"} <= tags(job).keys()
    job = replace(
        job, title="Quantum Physicist", description="Design detector systems."
    )
    before = evaluate(job, Search(categories=CATEGORIES), borderline=True)
    assert "no target category matched" in before.exclusions
    after = broaden(job, before)
    assert not after.exclusions and after.eligibility == before.eligibility
    assert broaden(
        job, replace(before, exclusions=(*before.exclusions, "hard constraint failed"))
    ).exclusions == ("hard constraint failed",)
    assert broaden(replace(job, title="Quantum Sales Engineer"), before).exclusions
    assert not tags(
        replace(
            job,
            title="Casting Specialist",
            description="We develop simulation software.",
        )
    )
    assert "quantitative" in tags(
        replace(job, title="Trader", description="Conduct quantitative research.")
    )
    assert "ml" in tags(
        replace(job, title="Systems Engineer", description="Train neural networks.")
    )
    assert "scientific_software" in tags(
        replace(job, title="Research Software Engineer")
    )


def test_concurrent_provider_lanes() -> None:
    barrier = Barrier(len(PROVIDERS), timeout=5)
    lock = Lock()
    calls: Counter[str] = Counter()
    running: set[str] = set()

    def mock(c: Company, client: httpx.Client) -> FetchResult:
        with lock:
            assert c.provider not in running
            running.add(c.provider)
            calls[c.provider] += 1
        barrier.wait()
        with lock:
            running.remove(c.provider)
        return feed()

    with patch.dict(PROVIDERS, {name: mock for name in PROVIDERS}):
        results = list(
            retrieve(
                [
                    Company("Example", str(n), name)
                    for n in range(2)
                    for name in PROVIDERS
                ]
            )
        )
    assert len(results) == 2 * len(PROVIDERS) and all(
        result.status == "complete" for _, result in results
    )
    assert set(calls.values()) == {2}


def test_pacing_and_backoff() -> None:
    clock = [100.0]
    starts = []

    def sleep(seconds: float) -> None:
        clock[0] += seconds

    def mock(req: httpx.Request) -> httpx.Response:
        starts.append(clock[0])
        return (
            httpx.Response(429, headers={"Retry-After": "3"})
            if len(starts) < 3
            else httpx.Response(200, json={})
        )

    pace = Pacer(1.5)
    with (
        patch("time.sleep", sleep),
        patch("time.monotonic", lambda: clock[0]),
        DailyClient(
            transport=httpx.MockTransport(mock),
            event_hooks={"request": [pace.before], "response": [pace.after]},
        ) as client,
    ):
        for _ in range(2):
            request(client, "https://example.org")
    assert starts == [100, 103, 106, 107.5]
    pace.after(httpx.Response(429, headers={"Retry-After": "120"}))
    assert pace.deferred


def test_resume_and_health(tmp_path: Path, settings: Settings) -> None:
    path = tmp_path / "jobs.db"

    def interrupted(
        db: sqlite3.Connection, companies: list[Company], offline: bool
    ) -> Iterator[tuple[Company, FetchResult]]:
        assert not db.in_transaction
        yield A, feed(JOB)
        assert not db.in_transaction
        raise KeyboardInterrupt

    with (
        pytest.raises(KeyboardInterrupt),
        storage.database(path, create=True) as db,
        patch("job_scout.daily.batches", interrupted),
    ):
        daily(db, [A, B], settings, False)
    with storage.database(path) as db:
        with patch.dict(
            PROVIDERS,
            {
                "lever": lambda *_: pytest.fail("repeated"),
                "ashby": lambda *_: feed(OTHER),
            },
        ):
            digest, code = daily(db, [A, B], settings, False)
        assert code == 0 and "new 2" in digest and "Boards 2" in digest
        assert db.execute("select count(*) from runs").fetchone()[0] == 1
        assert (
            db.execute(
                "select count(*) from health where last_success is not null and careers_url is not null"
            ).fetchone()[0]
            == 2
        )
        with patch.dict(
            PROVIDERS, {"lever": lambda *_: FetchResult((), "complete", 1, 0)}
        ):
            assert daily(db, [A], settings, False)[1] == 1
        assert (
            db.execute("select failures from health where source='lever'").fetchone()[0]
            == 1
        )
        assert db.execute("select max(misses) from jobs").fetchone()[0] == 0
        db.execute("update sources set access='restricted' where source='lever'")
        assert registry.register(db, [A, B]) == [B]


@pytest.mark.parametrize("use_req", [True, False])
def test_links_preserve_history(
    tmp_path: Path, settings: Settings, use_req: bool
) -> None:
    path = tmp_path / "history.db"
    a = replace(JOB, requisition_id="R42")
    b = (
        replace(OTHER, requisition_id="R42")
        if use_req
        else replace(OTHER, url=JOB.url + "?utm_source=other")
    )
    with (
        storage.database(path, create=True) as db,
        patch.dict(
            PROVIDERS, {"lever": lambda *_: feed(a), "ashby": lambda *_: feed(b)}
        ),
    ):
        digest, _ = daily(db, [A, B], settings, False)
        assert digest.count(" [new] ") == 1
        assert db.execute("select count(*) from job_links").fetchone()[0] == 1
        storage.track(db, 1, "interested", "applied", "keep")
    with storage.database(path) as db:
        assert "Fit " not in daily(db, [A, B], settings, True)[0]
        assert db.execute("select count(*) from jobs").fetchone()[0] == 2
        assert (
            db.execute("select note from events where note is not null").fetchone()[0]
            == "keep"
        )
        assert (
            db.execute("select application from jobs where id=1").fetchone()[0]
            == "applied"
        )
        c = replace(b, url=a.url, requisition_id="R43")
        with patch.dict(
            PROVIDERS, {"ashby": lambda *_: feed(c), "lever": lambda *_: feed(a)}
        ):
            daily(db, [A, B], settings, False)
        assert db.execute("select count(*) from job_links").fetchone()[0] == 0
        assert not db.execute("pragma foreign_key_check").fetchall()


def test_registry_scale(tmp_path: Path, settings: Settings) -> None:
    companies = [Company(f"Example {i}", f"lab{i}") for i in range(500)]
    with (
        storage.database(tmp_path / "test.db", create=True) as db,
        patch("job_scout.retrieval.fetch", lambda *_: feed()),
    ):
        digest, status = daily(db, companies, settings, False)
        assert "Boards 500 | incomplete 0" in digest and status == 0
        assert (
            db.execute(
                "select count(*) from health where latest='complete'"
            ).fetchone()[0]
            == 500
        )


def test_migrate_existing_history_and_aliases(
    tmp_path: Path, settings: Settings
) -> None:
    from job_scout.config import load_companies

    path = tmp_path / "legacy.db"
    path.touch(mode=0o600)
    legacy = sqlite3.connect(path)
    legacy.executescript(storage.SCHEMA)
    legacy.execute("INSERT INTO runs VALUES(1,'2026-01-01','daily',0,'old digest')")
    storage.record(
        legacy, 1, JOB, None, settings.assess(JOB), "prior", storage.fingerprint(JOB)
    )
    storage.track(legacy, 1, "interested", "interview", "saved")
    legacy.execute("DROP TABLE publication")  # Original V-E2 schema
    legacy.commit()
    legacy.close()
    config = tmp_path / "boards.toml"
    config.write_text(
        '[[companies]]\nprovider="lever"\nname="Example"\nboard_id="lab"\naliases=["Example Labs"]\nareas=["physics","ml"]\n'
    )
    with storage.database(path) as db:
        companies = load_companies(config)
        daily(db, companies, settings, True)
        registry.register(db, [replace(B, name="Example Labs")])
        assert db.execute("SELECT count(*) FROM employers").fetchone()[0] == 1
        assert (
            db.execute(
                "SELECT count(*) FROM areas WHERE category in ('physics','ml')"
            ).fetchone()[0]
            == 2
        )
        assert (
            db.execute("SELECT digest FROM runs WHERE id=1").fetchone()[0]
            == "old digest"
        )
        assert (
            db.execute(
                "SELECT note FROM events WHERE job=1 AND note IS NOT NULL"
            ).fetchone()[0]
            == "saved"
        )
        assert tuple(
            db.execute("SELECT id,feedback,application,seen_run FROM jobs").fetchone()
        ) == (1, "interested", "interview", 1)
        assert "research | 1 | 1" in registry.coverage(db)
        with pytest.raises(ValueError, match="Another local"), storage.database(path):
            pytest.fail("overlapping daily command")


def test_description_requires_task_evidence() -> None:
    assert not tags(
        replace(
            JOB,
            title="Project Engineer",
            description="At Example we build quantum computers. Manage schedules.",
        )
    )
    assert "physics" in tags(
        replace(JOB, title="Project Engineer", description="Develop quantum sensors.")
    )


def test_different_query_ids_and_employers(tmp_path: Path, settings: Settings) -> None:
    a = replace(JOB, url="https://example.org/jobs?id=1")
    b = replace(OTHER, url="https://example.org/jobs?id=2")
    c = Company("Other", "other", "lever")

    def lever(company: Company, client: httpx.Client) -> FetchResult:
        return feed(
            a if company == A else replace(a, company=c.name, board_id=c.board_id)
        )

    with (
        storage.database(tmp_path / "history.db", create=True) as db,
        patch.dict(PROVIDERS, {"lever": lever, "ashby": lambda *_: feed(b)}),
    ):
        output, _ = daily(db, [A, B, c], settings, False)
        assert output.count(" [new] ") == 3
        assert db.execute("SELECT count(*) FROM job_links").fetchone()[0] == 0


def test_overlapping_pages_are_partial() -> None:
    rows = [
        {"id": str(i), "text": "Engineer", "hostedUrl": f"https://example.org/{i}"}
        for i in range(2)
    ]
    pages = iter([rows, [dict(rows[1], text="Updated")]])
    with (
        patch("job_scout.providers.lever.PAGE_SIZE", 2),
        patch("time.sleep"),
        httpx.Client(
            transport=httpx.MockTransport(
                lambda req: httpx.Response(200, json=next(pages))
            )
        ) as client,
    ):
        result = PROVIDERS["lever"](A, client)
    assert result.status == "partial" and "Overlapping pages." in result.errors
