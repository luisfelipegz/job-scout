"""Daily pilot tests. All fixtures, databases and feedback are fictional."""

import json
import sqlite3
import subprocess
import sys
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

import pytest

from job_scout.__main__ import main
from job_scout.models import FetchResult, JobPosting
from job_scout.providers import PROVIDERS
from job_scout.storage import DATABASE, database

ROOT = Path(__file__).parents[1]
BODY = "PhD. Research in machine learning, optimization, data analysis. Python, SQL, NumPy and PyTorch."
ONE = JobPosting(
    "lever",
    "acme",
    "1",
    "Acme",
    "Research Scientist",
    "https://example.org/1",
    "Boston, MA",
    BODY,
)
TWO = replace(
    ONE,
    job_id="2",
    url="https://example.org/2",
    description=BODY + " 2 years of research experience.",
)
CONFIG = '[[companies]]\nname="Acme"\nboard_id="acme"\nprovider="lever"\n'


def feed(*jobs: JobPosting) -> FetchResult:
    return FetchResult(jobs, "complete", len(jobs), 0)


@pytest.fixture(autouse=True)
def sandbox(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    Path("private").mkdir()
    Path("private/config.toml").write_text(CONFIG)
    Path("private/search.toml").write_text("[search]")
    Path("private/profile.toml").write_text(
        (ROOT / "examples/profile.example.toml").read_text()
    )
    monkeypatch.setattr("job_scout.daily.time.sleep", lambda _: None)


def run(result: FetchResult, code: int = 0) -> None:
    with patch.dict(PROVIDERS, {"lever": lambda *_: result}):
        assert main(["daily"]) == code


def test_restart_across_processes() -> None:
    script = f"""
from job_scout.__main__ import main
from job_scout.providers import PROVIDERS
from job_scout.models import FetchResult,JobPosting
PROVIDERS["lever"]=lambda *_:{feed(ONE, TWO, ONE)!r}
raise SystemExit(main(['daily']))
"""

    def invoke() -> str:
        return subprocess.run(
            [sys.executable, "-c", script], capture_output=True, text=True, check=True
        ).stdout

    first = invoke()
    assert "Priority applications (1)" in first and "Worth reviewing (1)" in first
    assert "new 2" in first and "duplicate rows 1" in first
    second = invoke()
    assert "unchanged 2" in second and "#1 [" not in second and "#2 [" not in second
    with database() as db:
        assert db.execute("SELECT count(*) FROM jobs").fetchone()[0] == 2
        assert db.execute("SELECT count(*) FROM events").fetchone()[0] == 2
        assert db.execute("PRAGMA user_version").fetchone()[0] == 1
        assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    if sys.platform != "win32":
        assert DATABASE.stat().st_mode & 0o077 == 0


def test_changes_tracking_and_replay(capsys: pytest.CaptureFixture[str]) -> None:
    run(feed(ONE, TWO))
    initial = capsys.readouterr().out
    assert main(["daily", "--last"]) == 0
    assert capsys.readouterr().out == initial
    assert (
        main(["track", "1", "--feedback", "interested", "--note", "Discuss research"])
        == 0
    )
    assert main(["track", "1", "--application", "applied"]) == 0
    assert main(["track", "2", "--feedback", "dismissed"]) == 0
    capsys.readouterr()
    run(
        feed(
            replace(ONE, title="Applied Scientist"),
            replace(TWO, title="Senior Research Scientist"),
        )
    )
    output = capsys.readouterr().out
    assert (
        "changed 2" in output and "tracked 2" in output and "#2 [changed]" not in output
    )
    assert "Changes to tracked jobs" in output and "#1 [changed]" in output
    assert main(["history", "1", "--details"]) == 0
    out = capsys.readouterr().out
    assert all(
        x in out
        for x in [
            "Discuss research",
            "Research Scientist",
            "Applied Scientist",
            "applied",
            "fit-v3",
        ]
    )
    assert main(["track", "1", "--application", "interview"]) == 0
    assert main(["history", "--tracked"]) == 0
    assert "dismissed" in capsys.readouterr().out
    with database() as db:
        r = db.execute("SELECT * FROM jobs WHERE id=1").fetchone()
        assert r["first_seen"] <= r["last_seen"] and r["feedback"] == "interested"
        assert r["application"] == "interview"
        assert [
            x[0] for x in db.execute("SELECT kind FROM events WHERE job=1 ORDER BY id")
        ] == ["new", "interested", "applied", "changed", "interview"]


def test_no_false_closures(capsys: pytest.CaptureFixture[str]) -> None:
    run(feed(ONE))
    run(feed())
    run(FetchResult((TWO,), "partial", 2, 1, ("Bad row",)), 1)
    run(FetchResult((), "failed", 0, 0, ("HTTP 429",)), 1)
    run(feed(replace(TWO, job_id="")), 1)
    run(feed(TWO, replace(TWO, title="Conflict")), 1)
    with database() as db:
        assert [
            tuple(r) for r in db.execute("SELECT id,misses FROM jobs ORDER BY id")
        ] == [(1, 1), (2, 0)]
    run(feed(TWO))
    assert "possibly closed 1" in capsys.readouterr().out
    run(feed(ONE, TWO))
    assert "[reopened]" in capsys.readouterr().out
    with database() as db:
        assert db.execute("SELECT max(misses) FROM jobs").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM jobs").fetchone()[0] == 2


def test_multi_board_and_canonical_urls(capsys: pytest.CaptureFixture[str]) -> None:
    run(feed(ONE))
    other = replace(ONE, source="ashby", url=ONE.url + "?utm_source=other")
    cfg = Path("private/config.toml")
    cfg.write_text(CONFIG + CONFIG.replace("lever", "ashby"))
    with patch.dict(
        PROVIDERS, {"lever": lambda *_: feed(ONE), "ashby": lambda *_: feed(other)}
    ):
        assert main(["daily"]) == 0
    assert "Possible cross-provider duplicates" in capsys.readouterr().out
    with patch.dict(
        PROVIDERS,
        {
            "lever": lambda *_: 1 / 0,
            "ashby": lambda *_: feed(replace(other, title="Junior Scientist")),
        },
    ):
        assert main(["daily"]) == 1
    assert "changed 1" in capsys.readouterr().out
    cfg.write_text(CONFIG.replace("lever", "ashby"))
    with patch.dict(PROVIDERS, {"ashby": lambda *_: feed()}):
        assert main(["daily"]) == 0
    with database() as db:
        assert (
            db.execute("SELECT misses FROM jobs WHERE source='lever'").fetchone()[0]
            == 0
        )


def test_rescore_and_metadata(capsys: pytest.CaptureFixture[str]) -> None:
    run(feed(ONE))
    run(
        feed(
            replace(
                ONE, updated_at=datetime.now(UTC), url=ONE.url + "?utm_medium=email"
            )
        )
    )
    assert "unchanged 1" in capsys.readouterr().out
    Path("private/search.toml").write_text('[search]\nexclude_titles=["scientist"]')
    with patch.dict(PROVIDERS, {"lever": lambda *_: pytest.fail("network")}):
        assert main(["daily", "--rescore"]) == 0
        assert main(["history", "--queue", "audit"]) == 0
    assert "rescored 1" in capsys.readouterr().out
    with database() as db:
        r = db.execute("SELECT * FROM jobs").fetchone()
        assert r["queue"] == "audit" and r["seen_run"] == 2
        assert json.loads(r["assessment"])["fit"]["version"] == "fit-v3"
    Path("private/search.toml").write_text("[search]")
    run(feed(ONE))
    assert "[rescored]" in capsys.readouterr().out


def test_interrupt_rolls_back_entire_scan() -> None:
    run(feed(ONE))
    from job_scout.storage import record

    with (
        patch(
            "job_scout.storage.record",
            side_effect=[(1, "unchanged"), KeyboardInterrupt()],
        ),
        pytest.raises(KeyboardInterrupt),
    ):
        run(feed(ONE, TWO))
    with (
        patch("job_scout.storage.record", wraps=record),
        patch("job_scout.storage.missing", side_effect=KeyboardInterrupt),
        pytest.raises(KeyboardInterrupt),
    ):
        run(feed(TWO))
    with database() as db:
        assert db.execute("SELECT count(*) FROM runs").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM jobs").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM events").fetchone()[0] == 1


def test_refuse_unknown_database() -> None:
    with sqlite3.connect(DATABASE) as db:
        db.execute("PRAGMA user_version=99")
    DATABASE.chmod(0o600)
    with pytest.raises(ValueError, match="Unsupported"), database(create=True):
        pass
    assert DATABASE.exists()


def test_history_never_bootstraps() -> None:
    with pytest.raises(SystemExit):
        main(["history"])
    assert not DATABASE.exists()


def test_snapshot_and_first_seen(capsys: pytest.CaptureFixture[str]) -> None:
    with patch("job_scout.storage.now", return_value="2026-01-01T12:00:00+00:00"):
        run(feed(ONE))
    capsys.readouterr()
    with patch("job_scout.storage.now", return_value="2026-01-02T12:00:00+00:00"):
        run(feed(replace(ONE, description=BODY + " 2 years of research experience.")))
    out = capsys.readouterr().out
    assert "Worth reviewing (1)" in out and "#1 [changed]" in out
    with database() as db:
        job = db.execute("SELECT * FROM jobs").fetchone()
        assert job["first_seen"].startswith("2026-01-01")
        assert job["last_seen"].startswith("2026-01-02")
        snapshots = [
            json.loads(row[0])
            for row in db.execute("SELECT snapshot FROM events ORDER BY id")
        ]
        assert (
            snapshots[0]["description"] == BODY and snapshots[1]["description"] != BODY
        )


def test_database_privacy_and_corruption() -> None:
    DATABASE.write_bytes(b"broken database file")
    DATABASE.chmod(0o600)
    with pytest.raises(sqlite3.DatabaseError), database(create=True):
        pass
    assert DATABASE.read_bytes() == b"broken database file"
    if sys.platform != "win32":
        DATABASE.chmod(0o644)
        with pytest.raises(ValueError, match="permissions"), database():
            pass


def test_audit_retained_and_tracking_errors(capsys: pytest.CaptureFixture[str]) -> None:
    run(feed(replace(ONE, location="Munich")))
    assert "Priority applications (0)" in capsys.readouterr().out
    assert main(["history", "--queue", "audit"]) == 0
    assert "Munich" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        main(["track", "77", "--feedback", "revisit"])
    with pytest.raises(SystemExit):
        main(["track", "1"])
    with database() as db:
        assert db.execute("SELECT count(*) FROM events").fetchone()[0] == 1


def test_asap_backlog_and_unchanged_digest(capsys: pytest.CaptureFixture[str]) -> None:
    from datetime import timedelta

    now = datetime(2026, 1, 10, 12, tzinfo=UTC)
    Path("private/config.toml").write_text(CONFIG.replace("lever", "greenhouse"))
    recent = replace(ONE, source="greenhouse", published_at=now - timedelta(hours=72))
    old = replace(
        recent,
        job_id="3",
        url="https://example.org/3",
        published_at=now - timedelta(days=50),
        updated_at=now,
    )
    missing = replace(old, job_id="4", url="https://example.org/4", published_at=None)
    review = replace(TWO, source="greenhouse", published_at=now)
    unsuitable = replace(
        recent,
        job_id="5",
        url="https://example.org/5",
        location="Munich, Germany",
        published_at=now,
    )
    result = feed(old, recent, missing, review, unsuitable)
    with (
        patch("job_scout.storage.now", return_value=now.isoformat()),
        patch.dict(PROVIDERS, {"greenhouse": lambda *_: result}),
    ):
        assert main(["daily"]) == 0
        out = capsys.readouterr().out
        assert (
            "Apply ASAP (1)" in out
            and "Priority applications (2)" in out
            and "Worth reviewing (1)" in out
        )
        assert out.index("#2 [new]") < out.index("#1 [new]") and "#5 [new]" not in out
        assert (
            "age 72.0h" in out
            and "confidence high" in out
            and "Original publication uncertain" in out
        )
        assert out.count(recent.url) == 1
        assert main(["daily"]) == 0
        assert "Apply ASAP (0)" in capsys.readouterr().out
        assert main(["daily", "--current"]) == 0
        assert "Apply ASAP (1)" in capsys.readouterr().out
        assert main(["track", "2", "--application", "applied"]) == 0
        assert main(["daily", "--current"]) == 0
        assert "Apply ASAP (0)" in capsys.readouterr().out
    with database() as db:
        assert (
            db.execute("select queue from jobs where id=2").fetchone()[0] == "priority"
        )
        assert db.execute("select count(*) from runs").fetchone()[0] == 2


def test_reopening_keeps_original_publication(
    capsys: pytest.CaptureFixture[str],
) -> None:
    Path("private/config.toml").write_text(CONFIG.replace("lever", "greenhouse"))
    job = replace(
        TWO, source="greenhouse", published_at=datetime(2025, 1, 1, tzinfo=UTC)
    )
    responses = iter([feed(job), feed(), feed(), feed(replace(job, published_at=None))])
    with (
        patch("job_scout.storage.now", return_value="2026-01-10T00:00:00+00:00"),
        patch.dict(PROVIDERS, {"greenhouse": lambda *_: next(responses)}),
    ):
        for _ in range(4):
            assert main(["daily"]) == 0
    out = capsys.readouterr().out
    assert (
        "[reopened]" in out
        and "Published 2025-01-01" in out
        and "Apply ASAP (1)" not in out
    )


def test_ashby_republication_no_original(capsys: pytest.CaptureFixture[str]) -> None:
    Path("private/config.toml").write_text(CONFIG.replace("lever", "ashby"))
    job = replace(TWO, source="ashby", published_at=datetime(2025, 1, 1, tzinfo=UTC))
    newer = replace(job, published_at=datetime(2026, 1, 9, tzinfo=UTC))
    responses = iter([feed(job), feed(newer), feed(newer)])
    with (
        patch("job_scout.storage.now", return_value="2026-01-10T00:00:00+00:00"),
        patch.dict(PROVIDERS, {"ashby": lambda *_: next(responses)}),
    ):
        for _ in range(3):
            assert main(["daily"]) == 0
        assert main(["history", "1"]) == 0
    out = capsys.readouterr().out
    assert "Apply ASAP (1)" not in out and "last published 2026-01-09" in out
    assert out.count("republished") == 1 and out.count("[new] Acme") == 1


def test_freshness_ordering_without_reclassification(
    capsys: pytest.CaptureFixture[str],
) -> None:
    Path("private/config.toml").write_text(CONFIG.replace("lever", "greenhouse"))
    older = replace(
        ONE, source="greenhouse", published_at=datetime(2025, 1, 1, tzinfo=UTC)
    )
    newer = replace(
        older, job_id="2", url=TWO.url, published_at=datetime(2026, 1, 5, tzinfo=UTC)
    )
    with (
        patch("job_scout.storage.now", return_value="2026-01-10T00:00:00+00:00"),
        patch.dict(PROVIDERS, {"greenhouse": lambda *_: feed(older, newer)}),
    ):
        assert main(["daily"]) == 0
        initial = capsys.readouterr().out
        assert initial.index("#2 [new]") < initial.index("#1 [new]")
        Path("private/freshness.toml").write_text(
            "[freshness]\nmax_bonus=0\nasap_hours=0"
        )
        assert main(["daily", "--current"]) == 0
        original = capsys.readouterr().out
        assert original.index("#1 [cached]") < original.index("#2 [cached]")
        assert (
            "Priority applications (2)" in initial
            and "Priority applications (2)" in original
        )


def test_conflicting_first_publication_requires_review(
    capsys: pytest.CaptureFixture[str],
) -> None:
    Path("private/config.toml").write_text(CONFIG.replace("lever", "greenhouse"))
    job = replace(
        ONE, source="greenhouse", published_at=datetime(2025, 1, 1, tzinfo=UTC)
    )
    responses = iter(
        [feed(job), feed(replace(job, published_at=datetime(2026, 1, 9, tzinfo=UTC)))]
    )
    with (
        patch("job_scout.storage.now", return_value="2026-01-10T00:00:00+00:00"),
        patch.dict(PROVIDERS, {"greenhouse": lambda *_: next(responses)}),
    ):
        assert main(["daily"]) == main(["daily"]) == 0
        assert main(["daily", "--current"]) == 0
    output = capsys.readouterr().out
    assert "confidence conflicting" in output and "Apply ASAP (1)" not in output


def test_daily_rejects_sync_leads(capsys: pytest.CaptureFixture[str]) -> None:
    with patch("job_scout.daily.retrieve") as fetch, pytest.raises(SystemExit) as error:
        main(["daily", "--sync-leads"])
    assert error.value.code == 2
    assert "unrecognized arguments: --sync-leads" in capsys.readouterr().err
    fetch.assert_not_called()
    assert not DATABASE.exists()


def test_daily_preserves_local_history_without_sync() -> None:
    state = json.dumps({"links": {"1": {"identity": "example", "date": 46000}}})
    record = ("book", 5, "example", 46000, "Applied", 1, "verified")
    with patch("job_scout.sheets.cli.main") as sheets:
        run(feed(ONE))
        with database() as db:
            assert db.execute("SELECT count(*) FROM jobs").fetchone()[0] == 1
            assert db.execute("SELECT digest FROM runs").fetchone()[0]
            db.execute(
                "CREATE TABLE sheet_sync(book TEXT PRIMARY KEY, state TEXT NOT NULL)"
            )
            db.execute("INSERT INTO sheet_sync VALUES('book', ?)", (state,))
            db.execute("INSERT INTO historical_apps VALUES(?,?,?,?,?,?,?)", record)
        run(feed(ONE))
        with patch.dict(PROVIDERS, {"lever": lambda *_: feed(ONE)}):
            assert main(["daily", "--due"]) == 0
        for mode in ("--current", "--monitor", "--last", "--rescore"):
            assert main(["daily", mode]) == 0
        sheets.assert_not_called()
    with database() as db:
        assert [tuple(r) for r in db.execute("SELECT * FROM historical_apps")] == [
            record
        ]
        assert [tuple(r) for r in db.execute("SELECT * FROM sheet_sync")] == [
            ("book", state)
        ]


def test_monitor_complete_runs_only(capsys: pytest.CaptureFixture[str]) -> None:
    run(feed(ONE, TWO))
    assert "Active recommendations 2" in capsys.readouterr().out
    run(FetchResult((), "failed", 0, 0, ("offline",)), 1)
    run(feed(ONE, TWO))
    assert "Compared with daily #1 — Overlap 100.0%" in capsys.readouterr().out
    assert main(["track", "1", "--feedback", "skipped", "--reason", "timing"]) == 0
    assert main(["daily", "--monitor"]) == 0
    first = capsys.readouterr().out
    assert "skipped / timing 1" in first and "left 1" in first
    assert "No recorded decision (all local groups) 1" in first
    assert main(["daily", "--monitor"]) == 0
    assert first.endswith(capsys.readouterr().out)
    with database() as db:
        assert [r[0] for r in db.execute("SELECT run FROM monitoring")] == [1, 3]
        assert db.execute("SELECT count(*) FROM evaluations").fetchone()[0] == 2


def test_read_only_market_across_duplicate_sources(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from job_scout.skills.market import load

    first = replace(ONE, description="Requirements: Python. " + BODY * 3)
    other = replace(first, source="ashby", url=first.url + "?utm_source=other")
    Path("private/config.toml").write_text(CONFIG + CONFIG.replace("lever", "ashby"))
    with patch.dict(
        PROVIDERS, {"lever": lambda *_: feed(first), "ashby": lambda *_: feed(other)}
    ):
        assert main(["daily"]) == 0
    baseline = DATABASE.read_bytes()
    sample = load()
    assert len(sample.posts) == 1 and sample.raw == 2
    assert sample.posts[0].platforms == {"lever", "ashby"}
    assert main(["skills", "demand", "--category", "research", "--top", "1"]) == 0
    assert "|data analysis|1|" in capsys.readouterr().out  # alphabetical tie break
    assert main(["skills", "explain", "python"]) == 0
    assert "Requirements: Python" in capsys.readouterr().out
    assert DATABASE.read_bytes() == baseline
