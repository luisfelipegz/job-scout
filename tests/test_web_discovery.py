"""Bounded live workflow, with synthetic boards and temporary databases only."""

import argparse
import hashlib
import json
import runpy
import sqlite3
import sys
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

import web_discovery as worker
from application_bank import SCHEMA
from job_scout import daily
from job_scout.config import Company
from job_scout.models import FetchResult, JobPosting
from lead_bank import HEADERS, RATINGS, archive_lead, queues, save_feedback

ROOT = Path(__file__).parents[1]
COMPANY = Company("Acme", "example", "lever")
JOB = JobPosting(
    "lever",
    "example",
    "one",
    "Acme",
    "Machine Learning Research Scientist",
    "https://example.org/one",
    "New York, NY, USA",
    "PhD. Research in machine learning, optimization, data analysis. Python, SQL, NumPy and PyTorch. Early career.",
)
SECOND = replace(
    JOB,
    title=JOB.title + " - Simulation",
    job_id="two",
    url="https://example.org/two",
    location=None,
)


@pytest.fixture
def files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path, Path]:
    boards = tmp_path / "web_boards.toml"
    boards.write_text(
        '[[companies]]\nname="Acme"\nprovider="lever"\nboard_id="example"'
    )
    monkeypatch.setattr(worker, "BOARD_FILE", boards)
    legacy, apps, leads = (
        tmp_path / f"{k}.sqlite3" for k in ("legacy", "apps", "leads")
    )
    with closing(sqlite3.connect(legacy)) as db, db:
        db.executescript("""CREATE TABLE jobs(source,board,external_id,canonical,posting);
        INSERT INTO jobs VALUES('lever','example','known','example.org/old?','{}');
        CREATE TABLE sources(source,board,status,access,restrictions,mechanism);
        INSERT INTO sources VALUES('lever','example','active','public','','public_board');""")
    with closing(sqlite3.connect(apps)) as db, db:
        db.execute(SCHEMA)
        db.execute(
            "INSERT INTO applications VALUES('a','Old','Old title','','https://example.org/applied','','','Applied')"
        )
    with closing(sqlite3.connect(leads)) as db, db:
        db.execute(
            "CREATE TABLE leads(job_id INTEGER PRIMARY KEY,fields TEXT NOT NULL, application_ref TEXT)"
        )
        for i, status in enumerate(["New", "Applied", "Dismissed", "New"], 1):
            fields = dict.fromkeys(HEADERS, "") | {
                "Job Scout ID": str(i),
                "Lead status": status,
                "Application queue": "High priority",
                "Application URL": f"https://example.org/{i}",
                "Technical fit": "50",
                "Application priority": "1",
                "Feedback / Rejection Reason": "old note",
                "Web queue": "Review",
                "Archive reason": "Other" if i == 4 else "",
            }
            db.execute(
                "INSERT INTO leads VALUES(?,?,?)",
                (i, json.dumps(fields), "ref" if i == 2 else None),
            )
    return legacy, apps, leads


def scan(
    files: tuple[Path, Path, Path], *jobs: JobPosting, failed: bool = False
) -> dict[str, int | list[str]]:
    settings = daily.load_settings(
        argparse.Namespace(
            profile=ROOT / "examples/profile.example.toml",
            search=ROOT / "examples/search.example.toml",
            priority=None,
        )
    )
    feed = FetchResult(tuple(jobs), "failed" if failed else "complete", len(jobs), 0)
    with (
        patch.object(worker, "retrieve", return_value=[(COMPANY, feed)]) as fetch,
        patch.object(daily, "daily", side_effect=AssertionError),
    ):
        result = worker.discover(
            *files, [COMPANY, Company("Not allowed", "other")], settings
        )
    fetch.assert_called_once_with([COMPANY])
    return result


def test_live_path_offline(files: tuple[Path, Path, Path]) -> None:
    legacy, apps, leads = files
    before = legacy.read_bytes(), apps.read_bytes()
    with closing(sqlite3.connect(leads)) as db:
        old = db.execute("SELECT * FROM leads").fetchall()
    jobs = [
        JOB,
        SECOND,
        replace(JOB, job_id="known", url="https://example.org/changed"),
        replace(
            JOB,
            job_id="audit",
            title="Office Manager",
            url="https://example.org/audit",
            description="Manage an office.",
        ),
        *(
            replace(JOB, job_id=str(k), url=f"https://example.org/{k}?utm_source=test")
            for k in [1, 2, 3, 4, "applied"]
        ),
    ]
    result = scan(files, *jobs)
    assert result == {
        "examined": 9,
        "held_matches": 0,
        "waiting": 0,
        "returned": 0,
        "priority": 1,
        "review": 1,
        "known": 6,
        "neural": 0,
        "fallbacks": 2,
        "existing_scored": 0,
        "existing_fallbacks": 0,
        "inputs_unavailable": 1,
        "preliminary_skipped": 0,
        "inference_failures": 2,
        "reconsidered": 0,
        "reopened": 0,
        "enriched": 0,
        "reassessed": 0,
        "updated_scored": 0,
        "updated_fallbacks": 0,
        "errors": [],
    }
    groups = queues(leads)
    assert len(groups["Priority"]) == 1
    assert [r["Job Scout ID"] for r in groups["Review"]] == ["-2", "1"]
    # The previously rejected office role is also cached.
    assert scan(files, *jobs)["known"] == 9
    archive_lead(leads, groups["Priority"][0], "Other")
    assert scan(files, JOB, SECOND)["known"] == 2
    assert not queues(leads)["Priority"]
    with closing(sqlite3.connect(leads)) as db:
        for prior, after in zip(
            old, db.execute("SELECT * FROM leads WHERE job_id>0"), strict=True
        ):
            assert prior[0] == after[0] and prior[2] == after[2]
            assert json.loads(after[1]) == json.loads(prior[1]) | {
                "Discovery sources": "Website"
            }
        assert db.execute("SELECT count(*) FROM leads").fetchone() == (6,)
    assert before == (legacy.read_bytes(), apps.read_bytes())


def test_failures(files: tuple[Path, Path, Path]) -> None:
    path = files[2]
    assert scan(files, failed=True)["errors"]
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(
            "CREATE TRIGGER fail AFTER INSERT ON leads WHEN NEW.job_id=-2 BEGIN SELECT RAISE(FAIL,'test'); END"
        )
    before = path.read_bytes()
    with pytest.raises(sqlite3.IntegrityError):
        scan(files, JOB, SECOND)
    assert path.read_bytes() == before


@pytest.mark.parametrize("click", [True, False])
def test_click_only(click: bool) -> None:
    st = MagicMock()
    st.session_state = {"section": "Job Discovery"}
    st.columns.return_value = MagicMock(), MagicMock()
    st.button.side_effect = lambda label, **kw: (
        click and kw.get("key") == "discover_jobs"
    )
    with (
        patch.dict(sys.modules, {"streamlit": st}),
        patch(
            "lead_bank.queues",
            return_value={"Priority": [], "Review": [], "Unclassified": []},
        ),
        patch("lead_bank.run_discovery", return_value="Summary") as run,
    ):
        runpy.run_path(str(ROOT / "app.py"))
    assert run.call_count == int(click)
    if click:
        st.write.assert_any_call("Summary")


def test_cross_board_keys(files: tuple[Path, Path, Path]) -> None:
    first = replace(JOB, requisition_id="R1")
    assert scan(files, first)["priority"] == 1
    with closing(sqlite3.connect(files[2])) as db, db:
        db.execute(
            """UPDATE leads SET fields=json_set(fields,'$."Application URL"','https://example.org/edited') WHERE job_id=-1"""
        )
    other = replace(
        first,
        source="ashby",
        board_id="new",
        job_id="999",
        url="https://example.org/999",
    )
    with closing(worker.readonly(files[2])) as db:
        known: set[str] = set()
        worker.lead_index(db, known)
    assert worker.posting_keys(other) & known
    assert (
        worker.posting_keys(
            replace(other, requisition_id=None, url=JOB.url + "?gh_src=abc")
        )
        & known
    )
    assert not worker.posting_keys(replace(other, requisition_id="R2")) & known


def test_worker_summary() -> None:
    import subprocess

    import lead_bank

    with patch(
        "lead_bank.subprocess.run",
        return_value=subprocess.CompletedProcess(
            [],
            0,
            json.dumps(
                {
                    "examined": 3,
                    "known": 2,
                    "priority": 0,
                    "review": 0,
                    "errors": ["feed failed"],
                    "neural": 0,
                    "fallbacks": 0,
                    "existing_scored": 3,
                    "existing_fallbacks": 2,
                }
            ),
        ),
    ) as run:
        text = lead_bank.run_discovery()
        assert (
            "Added 0" in text and "Already known: 2" in text and "feed failed" in text
        )
        assert "Neural fallbacks: 0" in text and "Existing leads scored: 3" in text
        assert run.call_args.args[0][-1] == "web_discovery.py"
    with (
        patch(
            "lead_bank.subprocess.run",
            side_effect=subprocess.TimeoutExpired("worker", 180),
        ),
        pytest.raises(RuntimeError),
    ):
        lead_bank.run_discovery()


def test_source_snapshot_survives_feedback_archive_and_rediscovery(
    files: tuple[Path, Path, Path],
) -> None:
    legacy, apps, leads = files
    before = legacy.read_bytes(), apps.read_bytes()
    body = "  " + str(JOB.description) + "\r\n" + ('µm — β & "test"\n' * 500) + "  "
    job = replace(JOB, description=body, requisition_id="R-01")
    received = datetime(2026, 12, 24, 12, 13, 14, 123456, tzinfo=UTC)
    with patch.object(worker, "datetime") as clock:
        clock.now.side_effect = [received, datetime(2026, 12, 24, 12, 14, tzinfo=UTC)]
        assert scan(files, job)["priority"] == 1
    lead = queues(leads)["Priority"][0]
    assert lead["Original description"] == body
    assert (
        lead["Description SHA-256"] == hashlib.sha256(body.encode("utf-8")).hexdigest()
    )
    assert lead["Retrieved UTC"] == received.isoformat()
    assert (
        lead["Source"],
        lead["Source board ID"],
        lead["Source job ID"],
        lead["Source requisition ID"],
    ) == ("lever", "example", "one", "R-01")
    assert save_feedback(leads, lead, RATINGS[1], "Keep this note")
    archive_lead(leads, queues(leads)["Priority"][0], "Other")
    archived = leads.read_bytes()
    assert (
        scan(
            files,
            replace(job, description="Updated text", url="https://example.org/new"),
        )["known"]
        == 1
    )
    assert leads.read_bytes() == archived
    assert not queues(leads)["Priority"]
    with closing(worker.readonly(leads)) as db:
        stored = json.loads(
            db.execute("SELECT fields FROM leads WHERE job_id=-1").fetchone()[0]
        )
    assert stored["Original description"] == body
    assert stored["Feedback / Rejection Reason"] == "Keep this note"
    assert stored["Retrieved UTC"] == received.isoformat()
    assert before == (legacy.read_bytes(), apps.read_bytes())


def test_optional_requisition_and_old_leads(files: tuple[Path, Path, Path]) -> None:
    assert scan(files, SECOND)["review"] == 1
    new, old = queues(files[2])["Review"]
    assert new["Source requisition ID"] == ""
    assert new["Source job ID"] == "two"
    assert new["Original description"] == SECOND.description
    assert "Original description" not in old


def test_shadow_batch(files: tuple[Path, Path, Path], tmp_path: Path) -> None:
    """Use real private weights when available, but only synthetic jobs and skill rows."""
    import shutil

    import web_shadow as shadow

    source = shadow.model_path(ROOT / "private/job-scout.sqlite3")
    if not source.exists() or not shadow.PYTHON.exists():
        pytest.skip("Private inference runtime absent")
    legacy, apps, leads = files
    with closing(sqlite3.connect(legacy)) as db, db:
        db.executescript("""
        CREATE TABLE skill_inventory(id TEXT PRIMARY KEY,name,family,current_level,confirmed,theory,theory_confirmed,evidence,notes);
        CREATE TABLE skill_history(skill,source);
        INSERT INTO skill_inventory VALUES
        ('python','Python','Programming','none',1,'advanced',1,'{}',''),
        ('machine learning','ML','Methods','advanced',1,'advanced',1,'{}',''),
        ('reinforcement learning','RL','Methods','none',1,'none',1,'{}','');
        """)
    overrides = tmp_path / "web/skill-overrides.sqlite3"
    overrides.parent.mkdir()
    with closing(sqlite3.connect(overrides)) as db, db:
        db.executescript(
            "CREATE TABLE overrides(id,practical,theoretical);INSERT INTO overrides VALUES('python','advanced','advanced');"
        )
    control = tmp_path / "control.sqlite3"
    shutil.copyfile(leads, control)
    before = [p.read_bytes() for p in (legacy, apps, overrides)]
    filler = (
        " This position involves working with colleagues on several well documented projects across the organization. "
        * 2
    )
    jobs = [
        replace(
            JOB,
            job_id=str(20 + i),
            title=f"{JOB.title} {i}",
            url=f"https://example.org/{20 + i}",
            description=body + filler,
            location=JOB.location if i != 1 else None,
        )
        for i, body in enumerate(
            [
                "Required: Python and machine learning.",
                "Preferred: Python and SQL. Research in machine learning.",
                "Required: reinforcement learning. Python, SQL, NumPy and PyTorch.",
                "Join our team.",
            ]
        )
    ]
    jobs.append(replace(JOB, url="https://example.org/4", job_id="archived"))
    baseline = scan((legacy, apps, control), *jobs)
    with closing(worker.readonly(control)) as db:
        assert (
            json.loads(
                json.loads(
                    db.execute("SELECT fields FROM leads WHERE job_id=-1").fetchone()[0]
                )["Neural shadow"]
            )["fallback"]
            == "missing model"
        )
    target = shadow.model_path(legacy)
    target.parent.mkdir(parents=True)
    shutil.copyfile(source, target)
    shutil.copytree(
        ROOT / "private/qualification/support-1", tmp_path / "qualification/support-1"
    )
    actual = scan(files, *jobs)
    assert actual["neural"] == 3 and actual["fallbacks"] == 1
    for key in ("priority", "review", "known", "examined", "errors"):
        assert actual[key] == baseline[key]

    def visible(path: Path) -> dict[str, list[tuple[str, str, str]]]:
        return {
            k: [
                (r["Job Scout ID"], r["Technical fit"], r["Application priority"])
                for r in v
            ]
            for k, v in queues(path).items()
        }

    for group, values in visible(leads).items():
        assert sorted(values) == sorted(visible(control)[group])
    with closing(worker.readonly(leads)) as db:
        saved = [
            json.loads(r[0])
            for r in db.execute(
                "SELECT fields FROM leads WHERE job_id<0 ORDER BY job_id DESC"
            )
        ]
    assert [r["Source job ID"] for r in saved] == ["20", "21", "22", "23"]
    for item, job in zip(saved, jobs[:4], strict=True):
        assert (
            item["Original description"] == job.description
            and item["Source job ID"] == job.job_id
        )
    results = [json.loads(r["Neural shadow"]) for r in saved]
    for r, item in zip(results[:3], saved[:3], strict=True):
        assert r["fallback"] is None
        assert len(r["features"]) == 12 and len(r["classes"]) == 4
        assert sum(r["classes"]) == pytest.approx(1)
        assert r["S"] == r["classes"][3] + 0.5 * r["classes"][2]
        assert r["hybrid"] == (float(item["Technical fit"]) / 100 + r["S"]) / 2
        assert r["fingerprint"] == shadow.MODEL and len(r["skills"]) == 64
    assert results[0]["features"]["practical"] == 1
    assert results[2]["features"]["specialist_gaps"] == 1
    assert results[3]["fallback"] == "no qualification groups"
    prior = leads.read_bytes()
    assert scan(files, *jobs)["known"] == 5
    assert prior == leads.read_bytes()
    assert before == [p.read_bytes() for p in (legacy, apps, overrides)]


def test_shadow_timeout_keeps_fit(files: tuple[Path, Path, Path]) -> None:
    import subprocess

    import web_shadow as shadow

    target = shadow.model_path(files[0])
    target.parent.mkdir(parents=True)
    target.write_text("{}")
    with patch.object(
        subprocess, "run", side_effect=subprocess.TimeoutExpired("shadow", 15)
    ):
        assert scan(files, JOB)["priority"] == 1
    lead = queues(files[2])["Priority"][0]
    assert json.loads(lead["Neural shadow"])["fallback"] == "shadow timeout"
    assert lead["Original description"] == JOB.description


def test_run_lock(files: tuple[Path, Path, Path]) -> None:
    import fcntl

    with files[2].with_suffix(".discovery.lock").open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with patch.object(worker, "retrieve", side_effect=AssertionError):
            assert worker.discover(*files, [], MagicMock()) == {"busy": 1}
    assert scan(files, JOB)["priority"] == 1


def test_applied_identity_and_ineligible(files: tuple[Path, Path, Path]) -> None:
    with closing(sqlite3.connect(files[1])) as db, db:
        db.execute(
            "UPDATE applications SET company=?,position=?,job_url=?",
            (JOB.company, JOB.title, JOB.url),
        )
    before = files[1].read_bytes()
    other = replace(SECOND, title=JOB.title, requisition_id="R2")
    blocked = replace(
        JOB,
        job_id="blocked",
        url="https://example.org/blocked",
        description=f"{JOB.description} We do not offer visa sponsorship.",
    )
    result = scan(files, JOB, other, blocked)
    assert result["known"] == 3
    assert result["priority"] == result["review"] == 0
    assert not queues(files[2])["Priority"]
    assert files[1].read_bytes() == before


def test_hybrid_slots_and_existing_overrides(files: tuple[Path, Path, Path]) -> None:
    import web_shadow
    from lead_bank import update_lead

    jobs = [
        replace(
            JOB,
            job_id=str(i),
            title=f"{JOB.title} {i}",
            url=f"https://example.org/job{i}",
            description=f"{JOB.description} Example {i}.",
        )
        for i in range(5)
    ]

    def mock_batch(_path: Path, posts: list[dict[str, object]]) -> list[str]:
        return [
            web_shadow.metadata("missing")
            if "Example 2." in str(p["description"])
            else web_shadow.metadata(
                None, hybrid=0.9 if "Example 0." in str(p["description"]) else 0.5
            )
            for p in posts
        ]

    with patch.object(web_shadow, "batch", side_effect=mock_batch):
        result = scan(files, *jobs)
        assert result["neural"] == 4 and result["fallbacks"] == 1
        rows = queues(files[2])["Priority"]
        assert [r["Source job ID"] for r in rows] == ["0", "4", "2", "3", "1"]
        original = rows[0]
        update_lead(
            files[2],
            original,
            company=JOB.company,
            position=JOB.title,
            location="Edited",
            url=original["Application URL"],
            cv="",
            group="Review",
            notes="retain",
            concerns="verify",
        )
        save_feedback(
            files[2], queues(files[2])["Review"][0], RATINGS[0], "keep feedback"
        )
        with closing(worker.readonly(files[2])) as db:
            before = db.execute("SELECT * FROM leads ORDER BY job_id").fetchall()
        again = scan(files, *jobs)
        assert (
            again["known"] == 5
            and again["neural"] == 0
            and again["existing_scored"] == 4
        )
        with closing(worker.readonly(files[2])) as db:
            assert (
                before == db.execute("SELECT * FROM leads ORDER BY job_id").fetchall()
            )
        edited = queues(files[2])["Review"][0]
        assert (
            edited["Notes"] == "retain"
            and edited["Feedback / Rejection Reason"] == "keep feedback"
        )
    assert scan(files, *jobs)["existing_scored"] == 0
    assert [r["Source job ID"] for r in queues(files[2])["Priority"]] == [
        "4",
        "3",
        "2",
        "1",
    ]


def test_legacy_compatibility(files: tuple[Path, Path, Path]) -> None:
    with closing(sqlite3.connect(files[0])) as db, db:
        db.executescript(
            "ALTER TABLE jobs ADD COLUMN id; ALTER TABLE jobs ADD COLUMN assessment;"
        )
        db.execute(
            "UPDATE jobs SET id=1,posting=?,assessment=?",
            (
                json.dumps(
                    {
                        "company": "Acme",
                        "title": "Role",
                        "description": "body",
                        "url": JOB.url,
                    }
                ),
                json.dumps({"fit": {"version": "fit-v3", "score": 50}}),
            ),
        )
        lead = {
            "Job Scout ID": "1",
            "Technical fit": "50",
            "Employer": "Acme",
            "Job title": "Role",
            "Application URL": JOB.url,
        }
        assert worker.existing_input(db, lead) == {
            "version": "fit-v3",
            "fit": 50.0,
            "description": "body",
        }
        assert worker.existing_input(db, lead | {"Technical fit": "49"}) is None
        assert worker.existing_input(db, lead | {"Job title": "Other"}) is None


def test_order_cache_failure_is_atomic(files: tuple[Path, Path, Path]) -> None:
    import web_shadow

    with closing(sqlite3.connect(files[2])) as db, db:
        db.executescript("""
        CREATE TABLE web_order(identity TEXT PRIMARY KEY,hybrid REAL NOT NULL);
        INSERT INTO web_order VALUES('old',0.8);
        CREATE TRIGGER fail_order BEFORE INSERT ON web_order BEGIN SELECT RAISE(ABORT,'order failed'); END;
        """)
    before = files[2].read_bytes()
    with (
        patch.object(
            web_shadow, "batch", return_value=[web_shadow.metadata(None, hybrid=0.7)]
        ),
        pytest.raises(sqlite3.IntegrityError, match="order failed"),
    ):
        scan(files, JOB)
    assert before == files[2].read_bytes()


def test_history_and_archive_identity(files: tuple[Path, Path, Path]) -> None:
    with closing(sqlite3.connect(files[1])) as db, db:
        db.execute(
            "UPDATE applications SET company=?,position=?,job_url=''",
            ("ACME.", JOB.title.upper().replace(" ", "-")),
        )
    archived = replace(
        JOB, job_id="arch", url="https://EXAMPLE.org/4/?ref=ad", requisition_id="R3"
    )
    first = replace(
        JOB, job_id="first", url="https://example.org/first", requisition_id="R1"
    )
    second = replace(SECOND, requisition_id="R2")
    with patch("web_shadow.batch", side_effect=lambda _, posts: ["{}"] * len(posts)):
        result = scan(files, JOB, archived, first, second)
    assert result["known"] == 3
    with closing(sqlite3.connect(files[2])) as db:
        assert {
            json.loads(raw)["Source requisition ID"]
            for (raw,) in db.execute("SELECT fields FROM leads WHERE job_id < 0")
        } == {"R2"}
        assert (
            json.loads(
                db.execute("SELECT fields FROM leads WHERE job_id=4").fetchone()[0]
            )["Archive reason"]
            == "Other"
        )


def test_web_board_registry(files: tuple[Path, Path, Path]) -> None:
    """Only the intersection may run. No local-only or focused feeds."""
    worker.BOARD_FILE.write_text(
        "".join(
            f'[[companies]]\nname="Label"\nprovider="lever"\nboard_id="{key}"\n'
            for key in ("example", "restricted", "focused", "missing", "disabled")
        )
        + "enabled=false\n"
    )
    companies = [COMPANY] + [
        Company(key, key, "lever", focused=key == "focused")
        for key in ("restricted", "focused", "disabled", "extra")
    ]
    with closing(sqlite3.connect(files[0])) as db, db:
        db.executemany(
            "INSERT INTO sources VALUES('lever',?,'active','public',?,'public_board')",
            [
                (c.board_id, "blocked" if c.board_id == "restricted" else "")
                for c in companies[1:]
            ],
        )
    with patch.object(worker, "retrieve", return_value=[]) as fetch:
        result = worker.discover(*files, companies, MagicMock())
    fetch.assert_called_once_with([COMPANY])
    assert result["errors"] == [
        f"{key} unavailable or restricted"
        for key in ("restricted", "focused", "missing")
    ]


def test_expanded_feeds(
    files: tuple[Path, Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Use the real scheduler with synthetic responses and no network."""
    import httpx

    from job_scout.providers import PROVIDERS

    monkeypatch.setattr(worker, "BOARD_FILE", ROOT / "web_boards.toml")
    companies = worker.load_companies(worker.BOARD_FILE)
    keys = {(c.provider, c.board_id) for c in companies}
    assert len(keys) == len(companies) == 24
    assert {
        ("greenhouse", "towerresearchcapital"),
        ("lever", "rigetti"),
        ("ashby", "oratomic"),
        ("smartrecruiters", "WesternDigital"),
    } <= keys
    with closing(sqlite3.connect(files[0])) as db, db:
        db.executemany(
            "INSERT INTO sources VALUES(?,?,'active','public','','public_board')",
            sorted(keys),
        )
    settings = daily.load_settings(
        argparse.Namespace(
            profile=ROOT / "examples/profile.example.toml",
            search=ROOT / "examples/search.example.toml",
            priority=None,
        )
    )

    def feed(c: Company, client: httpx.Client) -> FetchResult:
        if c.board_id == "drweng":
            raise httpx.ReadTimeout("mock timeout")
        if c.board_id == "BoschGroup":
            client.event_hooks["response"][0](
                httpx.Response(429, headers={"Retry-After": "120"})
            )
            return FetchResult((), "failed", 0, 0, ("rate limited",))
        job = replace(
            JOB,
            source=c.provider,
            board_id=c.board_id,
            company=c.name,
            url=f"https://example.org/{c.board_id}/one",
            requisition_id="R1",
        )
        rows = [job]
        if c.board_id == "rigetti":
            rows.extend(
                [
                    job,
                    replace(
                        job,
                        job_id="two",
                        title=JOB.title + " - Simulation",
                        requisition_id="R2",
                        url=job.url + "-2",
                        location=None,
                    ),
                    replace(
                        job,
                        job_id="blocked",
                        requisition_id="R3",
                        url=job.url + "-3",
                        description=f"{job.description} We do not offer visa sponsorship.",
                    ),
                ]
            )
        return FetchResult(tuple(rows), "complete", len(rows), 0)

    for provider in PROVIDERS:
        monkeypatch.setitem(PROVIDERS, provider, feed)
    with patch.object(
        httpx.Client, "send", side_effect=AssertionError("No network")
    ) as send:
        result = worker.discover(*files, companies, settings)
        assert result["priority"] == 22 and result["review"] == 1
        assert result["fallbacks"] == 23 and result["known"] == 1
        assert len(result["errors"]) == 2
        saved = files[2].read_bytes()
        again = worker.discover(*files, companies, settings)
        # The sponsorship exclusion is cached alongside the 24 prior skips.
        assert again["known"] == 25 and again["priority"] == again["review"] == 0
        with closing(worker.readonly(files[2])) as db:
            assert db.execute(
                "SELECT outcome FROM reconsider_cache WHERE identity=?",
                ("feed:" + json.dumps(["lever", "rigetti", "blocked"]),),
            ).fetchone() == ("unselected",)
        assert saved == files[2].read_bytes()
        send.assert_not_called()
    with closing(sqlite3.connect(files[2])) as db:
        inserted = [
            json.loads(raw)
            for (raw,) in db.execute("SELECT fields FROM leads WHERE job_id<0")
        ]
    assert {(r["Source"], r["Source board ID"]) for r in inserted} == keys - {
        ("greenhouse", "drweng"),
        ("smartrecruiters", "BoschGroup"),
    }
    assert all(r["Original description"] == JOB.description for r in inserted)
    assert {
        r["Source requisition ID"]
        for r in inserted
        if r["Source board ID"] == "rigetti"
    } == {"R1", "R2"}


def test_gmail_pipeline(files: tuple[Path, Path, Path]) -> None:
    from gmail_alerts import Alert
    from gmail_discovery import Batch, collect

    legacy, apps, leads = files
    first = Alert("m1", "2026-01-01", "linkedin", "https://jobs.lever.co/example/one")
    overlap = replace(first, message="m2")
    incomplete = replace(first, url="https://www.linkedin.com/jobs/view/123")
    extra = replace(
        JOB,
        board_id="other",
        job_id="other-id",
        title=JOB.title + " - Simulation",
        url="https://jobs.lever.co/other/other-id",
        location=None,
    )
    link = replace(first, url=extra.url)
    messages = {"m1": [first, incomplete, link], "m2": [overlap]}
    other = Company("Example", "other", "lever")
    feed = FetchResult(
        (
            extra,
            replace(extra, job_id="unrelated", url="https://example.org/unrelated"),
        ),
        "complete",
        2,
        0,
    )
    with (
        patch("gmail_discovery.scan", return_value=(messages, 2, 0)),
        patch("gmail_discovery.retrieve", return_value=[(other, feed)]) as retrieve,
    ):
        batch = collect(legacy.parent, leads, [other, COMPANY])
        assert batch.extra == [extra]
        assert len(retrieve.call_args.args[0]) == 2
    old = apps.read_bytes(), legacy.read_bytes()
    with patch("gmail_discovery.optional", return_value=batch):
        summary = scan(files, JOB)
    assert summary["priority"] == 1 and summary["review"] == 1
    assert summary["gmail_incomplete"] == 1 and summary["gmail_duplicates"] == 2
    assert summary["fallbacks"] == 2
    original = queues(leads)["Priority"][0]
    assert {r["message"] for r in json.loads(original["Gmail alerts"])} == {"m1", "m2"}
    assert (
        original["Original description"] == JOB.description and original["Eligibility"]
    )
    with closing(sqlite3.connect(leads)) as db:
        saved = json.loads(
            db.execute("select summary from gmail_coverage_runs").fetchone()[0]
        )["counts"]["linkedin"]
        assert saved["full_evaluations"] == saved["full"] == saved["duplicates"] == 2
        assert saved["priority"] == saved["review"] == 1
        assert db.execute("SELECT count(*) FROM gmail_messages").fetchone() == (2,)
        assert db.execute("SELECT count(*) FROM gmail_postings").fetchone() == (3,)
        assert db.execute("SELECT count(*) FROM leads").fetchone() == (6,)
        assert db.execute(
            "SELECT count(*) FROM gmail_postings WHERE outcome LIKE 'Incomplete%'"
        ).fetchone() == (1,)
    with patch("gmail_discovery.scan", return_value=({}, 0, 0)) as check:
        collect(legacy.parent, leads, [])
        check.assert_called_once()
        assert check.call_args.args == (legacy.parent, {"m1", "m2"})
    save_feedback(leads, original, RATINGS[1], "unchanged")
    archive_lead(leads, queues(leads)["Priority"][0], "Other")
    again = Batch({"m3": [replace(first, message="m3")]}, 1)
    with patch("gmail_discovery.optional", return_value=again):
        assert scan(files, JOB)["known"] == 1
    assert not queues(leads)["Priority"]
    assert (apps.read_bytes(), legacy.read_bytes()) == old
    with closing(sqlite3.connect(leads)) as db:
        assert (
            "unchanged"
            in db.execute("SELECT fields FROM leads WHERE job_id=-1").fetchone()[0]
        )


def test_gmail_failure_isolation(files: tuple[Path, Path, Path]) -> None:
    import subprocess

    with (
        patch("gmail_auth.connected", return_value=True),
        patch(
            "gmail_discovery.subprocess.run",
            side_effect=subprocess.TimeoutExpired("gmail", 30),
        ),
    ):
        result = scan(files, JOB)
    assert result["priority"] == 1 and result["gmail_errors"] == 1
    assert "timed out" in str(result["errors"])


def test_gmail_savepoint_failure(files: tuple[Path, Path, Path]) -> None:
    from gmail_alerts import Alert
    from gmail_discovery import Batch

    with closing(sqlite3.connect(files[2])) as db, db:
        db.execute("CREATE TABLE gmail_messages(message_id TEXT PRIMARY KEY)")
        db.execute(
            "CREATE TRIGGER failure BEFORE INSERT ON gmail_messages BEGIN SELECT RAISE(ABORT,'test'); END"
        )
    card = Alert(
        "m1", "2026-01-01", "linkedin", "https://www.linkedin.com/jobs/view/1234"
    )
    with patch("gmail_discovery.optional", return_value=Batch({"m1": [card]}, 1)):
        result = scan(files, JOB)
    assert result["priority"] == 1 and result["gmail_errors"] == 1
    with closing(sqlite3.connect(files[2])) as db:
        assert not db.execute("SELECT * FROM gmail_messages").fetchall()
        assert not db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='gmail_postings'"
        ).fetchall()
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)


def test_gmail_subprocess_registry(files: tuple[Path, Path, Path]) -> None:
    import subprocess
    import time

    from gmail_discovery import optional

    legacy, _apps, leads = files
    with closing(sqlite3.connect(legacy)) as db, db:
        db.execute("ALTER TABLE sources ADD COLUMN verified_at TEXT")
        db.execute("ALTER TABLE sources ADD COLUMN careers_url TEXT")
        db.execute(
            "UPDATE sources SET verified_at='2026',careers_url='https://example.org'"
        )
    with patch("gmail_discovery.subprocess.run") as run:
        assert optional(legacy, leads, [COMPANY], time.monotonic()) is None
        run.assert_not_called()
        with patch("gmail_auth.connected", return_value=True):
            run.return_value = subprocess.CompletedProcess(
                [],
                0,
                json.dumps({"messages": {}, "examined": 0, "errors": 0, "extra": []}),
            )
            batch = optional(
                legacy,
                leads,
                [COMPANY, Company("Unverified", "other")],
                time.monotonic(),
            )
            assert batch is not None and not batch.errors
            assert json.loads(run.call_args.kwargs["input"])[2] == [
                ["Acme", "example", "lever"]
            ]


@pytest.mark.parametrize(
    "title,location,snippet,expected",
    [
        ("Quantitative Researcher", "", "", "Review"),
        ("Semiconductor Test Engineer", "", "", "Review"),
        ("Research Scientist", "", "", "Review"),
        ("Physics Research Scientist", "", "", "Review"),
        ("Data Scientist", "New York, NY", "Early career", "Priority"),
        ("Machine Learning Engineer", "New York, NY", "US citizenship required", None),
        ("Cashier", "New York, NY", "", None),
        ("Director of Sales", "New York, NY", "", None),
        ("Data Scientist", "Toronto, Canada", "", None),
        ("Senior Data Scientist", "Chicago, IL", "", "Review"),
        (
            "Research Scientist",
            "Chicago, IL",
            "Must have 15 years of industry experience",
            None,
        ),
    ],
)
def test_preliminary_screen(
    title: str, location: str, snippet: str, expected: str | None
) -> None:
    from gmail_alerts import Alert
    from job_scout.expansion.options import Access
    from lead_recovery import preliminary

    settings = replace(
        daily.load_settings(
            argparse.Namespace(
                profile=ROOT / "examples/profile.example.toml",
                search=ROOT / "examples/search.example.toml",
                priority=None,
            )
        ),
        access=Access(citizen=False),
    )
    assert (
        preliminary(
            Alert(
                "msg",
                "date",
                "linkedin",
                JOB.url,
                title,
                location=location,
                snippet=snippet,
            ),
            settings,
        )
        == expected
    )


def test_preliminary_progression(files: tuple[Path, Path, Path]) -> None:
    from gmail_alerts import Alert
    from gmail_discovery import Batch
    from lead_bank import lead_entry, update_lead

    lead_db = files[2]
    card = Alert(
        "msg",
        "date",
        "linkedin",
        "https://jobs.lever.co/example/one",
        JOB.title,
        JOB.company,
        "New York",
    )

    def batch() -> Batch:
        return Batch({"msg": [card]}, 1)

    with (
        patch("gmail_discovery.optional", return_value=batch()),
        patch.object(worker.web_shadow, "batch", return_value=[]) as infer,
    ):
        summary = scan(files)
        assert not infer.call_args.args[1]
    assert summary["gmail_review"] == 1 and summary["gmail_preliminary"] == 1
    with closing(worker.readonly(lead_db)) as db:
        saved = json.loads(
            db.execute("select summary from gmail_coverage_runs").fetchone()[0]
        )["counts"]["linkedin"]
        assert (
            saved["preliminary_evaluations"]
            == saved["preliminary"]
            == saved["review"]
            == 1
        )
    original = queues(lead_db)["Review"][-1]
    label = lead_entry(original, "Review")[0]
    assert (
        "Email" in label and "Website" not in label and "Limited Information" in label
    )
    assert (
        not original["Technical fit"]
        and "Neural shadow" not in original
        and "Original description" not in original
    )
    with patch("gmail_discovery.optional", return_value=batch()):
        assert not scan(files)["review"]
    save_feedback(lead_db, original, RATINGS[0], "keep")
    update_lead(
        lead_db,
        queues(lead_db)["Review"][-1],
        company="ACME",
        position=JOB.title,
        location="New York",
        url=original["Application URL"],
        cv="ML",
        group="Priority",
        notes="keep notes",
        concerns="Manual",
    )
    with patch("gmail_discovery.optional", return_value=batch()):
        summary = scan(files, replace(JOB, description=JOB.description * 3))
    assert (
        summary["gmail_enriched"] == 1
        and not summary["priority"]
        and not summary["review"]
    )
    full = queues(lead_db)["Priority"][0]
    assert (
        full["Job Scout ID"] == original["Job Scout ID"]
        and full["Original description"] == JOB.description * 3
    )
    assert (
        full["Web queue"] == "Priority"
        and full["Notes"] == "keep notes"
        and full["Qualification check"] == "Manual"
    )
    assert full["Employer"] == "ACME" and full["Fit rating"] == RATINGS[0]
    label = lead_entry(full, "Priority")[0]
    assert (
        "Website" in label and "Email" in label and "Limited Information" not in label
    )
    assert scan(files, replace(JOB, description=JOB.description * 3))["known"] == 1


def test_email_only_upgrade_and_cross_source(files: tuple[Path, Path, Path]) -> None:
    from gmail_alerts import Alert
    from gmail_discovery import Batch
    from lead_bank import lead_entry

    card = Alert(
        "a", "date", "linkedin", "https://jobs.lever.co/example/one", JOB.title
    )
    with patch(
        "gmail_discovery.optional", return_value=Batch({"a": [card]}, 1, extra=[JOB])
    ):
        assert scan(files)["gmail_priority"] == 1
    lead = queues(files[2])["Priority"][0]
    assert (
        lead["Discovery sources"] == "Email"
        and "Limited Information" not in lead_entry(lead, "Priority")[0]
    )
    assert scan(files, JOB)["known"] == 1
    both = queues(files[2])["Priority"][0]
    assert both == lead | {"Discovery sources": "Website Email"}
    assert scan(files, JOB)["known"] == 1


def test_recover_once(files: tuple[Path, Path, Path]) -> None:
    from dataclasses import asdict

    from gmail_alerts import Alert
    from gmail_discovery import collect

    dbpath = files[2]
    url = "https://www.linkedin.com/jobs/view/123"
    card = Alert("abc", "date", "linkedin", url)
    with closing(sqlite3.connect(dbpath)) as db, db:
        db.executescript("""CREATE TABLE gmail_messages(message_id TEXT PRIMARY KEY);
        INSERT INTO gmail_messages VALUES('abc');
        CREATE TABLE gmail_postings(posting_key TEXT PRIMARY KEY,evidence TEXT,outcome TEXT);""")
        db.execute(
            "INSERT INTO gmail_postings VALUES(?,?,?)",
            (
                worker.storage.canonical(url),
                json.dumps({"abc": asdict(card)}),
                "Incomplete: no matching verified feed description",
            ),
        )
    with patch(
        "gmail_discovery.scan",
        return_value=({"abc": [replace(card, title="Quantitative Trader")]}, 1, 0),
    ) as check:
        result = collect(files[0].parent, dbpath, [])
        assert check.call_args.kwargs["retry"] == ("abc",)
    with patch("gmail_discovery.optional", return_value=result):
        assert scan(files)["gmail_review"] == 1
    with patch("gmail_discovery.scan", return_value=({}, 0, 0)) as check:
        result = collect(files[0].parent, dbpath, [])
        check.assert_called_once()
        assert check.call_args.args == (files[0].parent, {"abc"})
    with closing(sqlite3.connect(dbpath)) as db:
        assert db.execute("SELECT parser FROM gmail_messages").fetchone() == (4,)
        assert db.execute("SELECT count(*) FROM leads").fetchone() == (5,)
    with patch("gmail_discovery.optional", return_value=result):
        assert scan(files)["review"] == 0


def test_website_first_archived_and_backfill(files: tuple[Path, Path, Path]) -> None:
    from gmail_alerts import Alert
    from gmail_discovery import Batch
    from lead_bank import lead_entry

    assert scan(files, JOB)["priority"] == 1
    lead = queues(files[2])["Priority"][0]
    assert lead["Discovery sources"] == "Website"
    assert "Website" in lead_entry(lead, "Priority")[0]
    archive_lead(files[2], lead, "Other")
    card = Alert(
        "m", "date", "linkedin", "https://jobs.lever.co/example/one", JOB.title
    )
    with patch("gmail_discovery.optional", return_value=Batch({"m": [card]}, 1)):
        summary = scan(files)
    assert summary["gmail_duplicates"] == 1 and not queues(files[2])["Priority"]
    with closing(sqlite3.connect(files[2])) as db:
        raw = db.execute("SELECT fields FROM leads WHERE job_id=-1").fetchone()[0]
        row = json.loads(raw)
        assert (
            row["Discovery sources"] == "Website Email"
            and row["Archive reason"] == "Other"
        )
        assert (
            row["Original description"] == JOB.description
            and row["Neural shadow"] == lead["Neural shadow"]
        )
        assert db.execute("select count(*) from leads").fetchone() == (5,)


def test_parser_v4_replaces_shifted_fields_once(files, capsys):
    from dataclasses import asdict

    from gmail_alerts import Alert
    from gmail_diagnostics import inspect
    from gmail_discovery import collect, reference

    legacy, _, path = files
    url = "https://www.linkedin.com/jobs/view/1234567"
    bad = Alert(
        "old", "date", "linkedin", url, "-" * 57, "Wrong title", "Wrong company"
    )
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript("""CREATE TABLE gmail_messages(message_id TEXT PRIMARY KEY, parser INTEGER);
        INSERT INTO gmail_messages VALUES('old',2);
        CREATE TABLE gmail_postings(posting_key TEXT PRIMARY KEY,evidence TEXT,outcome TEXT);""")
        db.execute(
            "INSERT INTO gmail_postings VALUES(?,?,?)",
            (
                reference(url),
                json.dumps({"old": asdict(bad)}),
                "excluded by preliminary screening",
            ),
        )
    good = replace(
        bad, title="Quantitative Researcher, PhD", employer="Example", location=""
    )
    with patch("gmail_discovery.scan", return_value=({"old": [good]}, 1, 0)) as fetch:
        batch = collect(legacy.parent, path, [])
        assert fetch.call_args.kwargs["retry"] == ("old",)
    with patch("gmail_discovery.optional", return_value=batch):
        assert scan(files)["gmail_review"] == 1
    before = path.read_bytes()
    inspect(path)
    row = json.loads(capsys.readouterr().out)
    assert path.read_bytes() == before
    assert (
        row["linkedin_id"],
        row["title"],
        row["employer"],
        row["location"],
        row["parser"],
    ) == ("1234567", good.title, "Example", "", 4)
    assert row["outcome"].startswith("preliminary ")
    with patch("gmail_discovery.scan", return_value=({}, 0, 0)) as fetch:
        again = collect(legacy.parent, path, [])
        fetch.assert_called_once()
        assert fetch.call_args.args == (legacy.parent, {"old"})
        assert not again.links


def test_conflicts_and_invalid_titles_never_screened(files):
    from gmail_alerts import Alert
    from gmail_discovery import Batch

    a = Alert(
        "a",
        "date",
        "linkedin",
        "https://www.linkedin.com/jobs/view/9999",
        "Research Scientist",
        "Lab",
    )
    b = replace(a, message="b", employer="Different")
    invalid = replace(a, url=a.url + "1", title="-" * 57)
    batch = Batch({"a": [a, invalid], "b": [b]}, 2)
    with (
        patch("gmail_discovery.optional", return_value=batch),
        patch.object(worker.recovery, "preliminary") as screen,
    ):
        result = scan(files)
        screen.assert_not_called()
    assert [
        result["gmail_" + k]
        for k in (
            "extracted",
            "duplicates",
            "conflicts",
            "unusable",
            "preliminary",
            "priority",
            "review",
            "errors",
        )
    ] == [3, 1, 1, 1, 0, 0, 0, 0]


def test_submission_blocks_gmail_enrichment_and_multiple_urls(files):
    from gmail_alerts import Alert
    from gmail_discovery import Batch

    _, apps, leads = files
    with closing(sqlite3.connect(apps)) as db, db:
        db.execute(
            """UPDATE applications SET company='ACME, Inc.',position=?,stage='Rejected',
            applied='2025-01-01',job_url='https://other.org/job
https://example.org/one?utm_source=alert'""",
            (JOB.title.upper().replace(" ", "-"),),
        )
    snapshot = apps.read_bytes()
    first = Alert(
        "m",
        "date",
        "linkedin",
        "https://www.linkedin.com/jobs/view/99999",
        JOB.title,
        JOB.company,
        "Boston",
    )
    second = replace(first, url="https://jobs.lever.co/acme/other")
    extra = replace(JOB, url=second.url, job_id="other", requisition_id="ABC")
    batch = Batch({"m": [first, second]}, 1, extra=[extra])
    with (
        patch("gmail_discovery.optional", return_value=batch),
        patch.object(worker.recovery, "preliminary", side_effect=AssertionError),
    ):
        summary = scan(
            files,
            replace(JOB, company="Different", title="Other"),
            replace(extra, url="https://other.org/new", location="Miami"),
        )
    assert summary["known"] == 3
    assert summary["gmail_duplicates"] == 2
    assert summary["gmail_preliminary"] == summary["priority"] == summary["review"] == 0
    assert apps.read_bytes() == snapshot
    assert not queues(leads, apps)["Priority"]


def test_cross_source_projection_late_application_and_rescore(files):
    from gmail_alerts import Alert
    from gmail_discovery import Batch
    from lead_bank import lead_entry, lead_overview

    _, apps, leads = files
    card = Alert(
        "m",
        "date",
        "linkedin",
        "https://www.linkedin.com/jobs/view/12345",
        JOB.title,
        JOB.company,
        "Chicago",
    )
    with patch("gmail_discovery.optional", return_value=Batch({"m": [card]}, 1)):
        result = scan(files, JOB)
    assert result["priority"] == 1 and result["review"] == 0
    assert result["gmail_preliminary"] == 1
    (row,) = queues(leads, apps)["Priority"]
    assert row["Original description"] == JOB.description
    label, _ = lead_entry(row, "Priority")
    assert "Website" in label and "Email" in label
    save_feedback(leads, row, RATINGS[0], "retain this note")
    with closing(worker.readonly(leads)) as db:
        originals = db.execute(
            "SELECT * FROM leads WHERE job_id<0 ORDER BY job_id"
        ).fetchall()
    assert {json.loads(r[1])["Application URL"] for r in originals} == {
        JOB.url,
        card.url,
    }
    assert sum(g == "Priority" for g, *_ in lead_overview(leads, apps)) == 1
    with closing(sqlite3.connect(apps)) as db, db:
        db.execute(
            "UPDATE applications SET company=?,position=?,stage='Draft'",
            (JOB.company, JOB.title),
        )
    assert len(queues(leads, apps)["Priority"]) == 1
    with closing(sqlite3.connect(apps)) as db, db:
        db.execute("UPDATE applications SET applied='2026-01-01',stage='Applied'")
    before = apps.read_bytes(), leads.read_bytes()
    assert not queues(leads, apps)["Priority"]
    assert all(g != "Priority" for g, *_ in lead_overview(leads, apps))
    assert before == (apps.read_bytes(), leads.read_bytes())
    for _ in range(2):
        with patch.object(worker.web_shadow, "batch", return_value=[]) as shadow:
            assert scan(files, JOB)["priority"] == 0
            assert not shadow.call_args.args[1]
    assert before[0] == apps.read_bytes()
    with closing(worker.readonly(leads)) as db:
        assert (
            db.execute("SELECT * FROM leads WHERE job_id<0 ORDER BY job_id").fetchall()
            == originals
        )


def test_disputed_preliminary_identity_preserved(files):
    from gmail_alerts import Alert
    from gmail_discovery import Batch

    _, apps, leads = files
    card = Alert(
        "m",
        "date",
        "linkedin",
        "https://www.linkedin.com/jobs/view/98765",
        JOB.title,
        JOB.company,
    )
    with patch("gmail_discovery.optional", return_value=Batch({"m": [card]}, 1)):
        assert scan(files)["review"] == 1
    with closing(sqlite3.connect(leads)) as db, db:
        db.execute(
            "UPDATE gmail_postings SET evidence=?",
            (
                json.dumps(
                    {
                        "m": {
                            "employer": "Other",
                            "title": "Jobs similar to Research Scientist",
                        }
                    }
                ),
            ),
        )
    snapshot = leads.read_bytes()
    assert [r["Job Scout ID"] for r in queues(leads, apps)["Review"]] == ["1"]
    assert leads.read_bytes() == snapshot


def test_history_rechecked_after_scoring(files):
    def submit_during_scan(_legacy, posts):
        with closing(sqlite3.connect(files[1])) as db, db:
            db.execute(
                "UPDATE applications SET company=?,position=?,applied='2025-01-02'",
                (JOB.company, JOB.title),
            )
        return ["{}"] * len(posts)

    with patch("web_shadow.batch", side_effect=submit_during_scan):
        assert scan(files, JOB)["priority"] == 0
    with closing(worker.readonly(files[2])) as db:
        assert db.execute("SELECT count(*) FROM leads WHERE job_id<0").fetchone() == (
            0,
        )


def test_two_requisitions_one_visible_role(files):
    from lead_bank import lead_overview

    _, apps, leads = files
    second = replace(SECOND, title=JOB.title, requisition_id="R2", location="Miami, FL")
    first = replace(JOB, requisition_id="R1")
    for expected in (1, 0):
        result = scan(files, first, second)
        assert result["priority"] + result["review"] == expected
        assert (
            sum(g in {"Priority", "Review"} for g, *_ in lead_overview(leads, apps))
            == 2
        )
    with closing(worker.readonly(leads)) as db:
        assert {
            json.loads(raw)["Source requisition ID"]
            for (raw,) in db.execute("SELECT fields FROM leads WHERE job_id<0")
        } == {"R1", "R2"}


@pytest.mark.parametrize(
    "case",
    ["submitted", "different", "manual", "archived", "conflict", "metadata", "missing"],
)
def test_v4_repair(files, case, capsys):
    from dataclasses import asdict

    from gmail_alerts import Alert
    from gmail_diagnostics import inspect
    from gmail_discovery import collect, reference
    from lead_recovery import partial_lead, sources

    legacy, apps, path = files
    url = "https://www.linkedin.com/jobs/view/123456"
    old = Alert(
        "private-id",
        "date",
        "linkedin",
        url,
        "Quantitative Researcher",
        "Old",
        "Chicago",
    )
    if case == "metadata":
        old = replace(old, employer="", location="")
    incorrect = (
        old
        if case == "metadata"
        else replace(
            old, title="Jobs similar to Applied Researcher", employer="Other", parser=3
        )
    )
    row = partial_lead(old, -1, "Review")
    sources(row, cards=[old])
    if case in ("manual", "metadata"):
        row.update(
            {"Notes": "retain", "Fit rating": "3/3 Strong Fit", "Web queue": "Review"}
        )
    if case == "archived":
        row["Archive reason"] = "Other"
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript("""CREATE TABLE gmail_messages(message_id TEXT PRIMARY KEY,parser INTEGER);
           INSERT INTO gmail_messages VALUES('private-id',3);
           CREATE TABLE gmail_postings(posting_key TEXT PRIMARY KEY,evidence TEXT,outcome TEXT);""")
        db.execute("INSERT INTO leads VALUES(-1,?,NULL)", (json.dumps(row),))
        db.execute(
            "INSERT INTO gmail_postings VALUES(?,?,?)",
            (
                reference(url),
                json.dumps({old.message: asdict(incorrect)}),
                "preliminary -1",
            ),
        )
    corrected = replace(
        old,
        title="Research Scientist" if case != "metadata" else old.title,
        employer="Other",
        location="Boston",
        parser=4,
        conflict=case == "conflict",
    )
    if case == "missing":
        corrected = replace(corrected, title="", employer="")
    if case == "submitted":
        with closing(sqlite3.connect(apps)) as db, db:
            db.execute(
                "UPDATE applications SET company=?,position=?,stage='Rejected'",
                (corrected.employer, corrected.title),
            )
    before = apps.read_bytes()
    with patch(
        "gmail_discovery.scan", return_value=({old.message: [corrected]}, 1, 0)
    ) as fetch:
        batch = collect(legacy.parent, path, [])
        assert fetch.call_args.kwargs["retry"] == (old.message,)
    with patch("gmail_discovery.optional", return_value=batch):
        scan(files)
    with closing(worker.readonly(path)) as db:
        saved = json.loads(
            db.execute("SELECT fields FROM leads WHERE job_id=-1").fetchone()[0]
        )
        assert db.execute("SELECT count(*) FROM leads").fetchone() == (5,)
        evidence = json.loads(
            db.execute("SELECT evidence FROM gmail_postings").fetchone()[0]
        )
        assert evidence[old.message]["history"][0]["title"] == incorrect.title
        assert json.loads(saved["Gmail alerts"])[0]["title"] == old.title
    visible = [
        r
        for group in queues(path, apps).values()
        for r in group
        if r["Job Scout ID"] == "-1"
    ]
    assert bool(visible) == (case in ("different", "metadata"))
    assert saved["Application URL"] == url and apps.read_bytes() == before
    if case in ("manual", "archived", "conflict", "missing"):
        assert saved["Employer"] == old.employer and saved["Job title"] == old.title
    else:
        assert saved["Employer"] == "Other" and saved["Location"] == "Boston"
    if case in ("manual", "metadata"):
        assert saved["Notes"] == "retain" and saved["Fit rating"] == row["Fit rating"]
    snapshot = path.read_bytes()
    counts = inspect(path, latest=True, summary=True)["counts"]
    assert counts["extracted_references"] == counts["unique_posting_ids"] == 1
    assert counts["application_duplicates"] == int(case == "submitted")
    assert "private-id" not in capsys.readouterr().out
    with patch("gmail_discovery.scan", return_value=({}, 0, 0)) as fetch:
        assert not collect(legacy.parent, path, []).links
        fetch.assert_called_once()
        assert fetch.call_args.args == (legacy.parent, {old.message})
    assert snapshot == path.read_bytes()


def test_v4_registry_counts_and_conflict_recovery(files, capsys):
    from dataclasses import asdict

    from gmail_alerts import Alert
    from gmail_diagnostics import inspect
    from gmail_discovery import collect, reference

    legacy, _, path = files
    first = Alert(
        "secret-a",
        "date",
        "linkedin",
        "https://www.linkedin.com/jobs/view/11111",
        "Jobs similar to ML Engineer",
        "Acme",
        parser=3,
    )
    second = replace(first, message="secret-b", title="ML Engineer", employer="")
    third = replace(
        first,
        message="secret-c",
        url=first.url + "2",
        title="Research Scientist",
        conflict=True,
    )
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript("""CREATE TABLE gmail_messages(message_id TEXT PRIMARY KEY,parser INTEGER);
            CREATE TABLE gmail_postings(posting_key TEXT PRIMARY KEY,evidence TEXT,outcome TEXT);""")
        for cards, outcome in [
            ([first, second], "known"),
            ([third], "Conflicting extraction evidence"),
        ]:
            db.executemany(
                "INSERT INTO gmail_messages VALUES(?,3)", [(c.message,) for c in cards]
            )
            db.execute(
                "INSERT INTO gmail_postings VALUES(?,?,?)",
                (
                    reference(cards[0].url),
                    json.dumps({c.message: asdict(c) for c in cards}),
                    outcome,
                ),
            )
    old = inspect(path, summary=True)["counts"]
    assert old["extracted_references"] == old["conflicting_references"] == 3
    assert old["unique_conflicting_posting_ids"] == 2 and old["invalid_titles"] == 1
    assert (
        inspect(path, latest=True, summary=True)["counts"]["extracted_references"] == 0
    )
    fresh = [
        replace(first, title="ML Engineer", parser=4),
        replace(second, parser=4),
        replace(third, parser=4, employer="", conflict=False),
    ]
    with patch(
        "gmail_discovery.scan", return_value=({c.message: [c] for c in fresh}, 3, 0)
    ):
        batch = collect(legacy.parent, path, [])
    assert batch.conflicts == {reference(third.url)}
    with patch("gmail_discovery.optional", return_value=batch):
        result = scan(files)
    assert result["gmail_conflicts"] == 1
    counts = inspect(path, latest=True, summary=True)["counts"]
    assert counts["extracted_references"] == counts["superseded_observations"] == 3
    assert counts["unique_posting_ids"] == counts["missing_employers"] == 2
    assert counts["resolved_conflicts"] == counts["unique_conflicting_posting_ids"] == 1
    assert counts["conflicting_references"] == 1 and counts["missing_locations"] == 3
    inspect(path, latest=True)
    assert "secret-" not in capsys.readouterr().out


def _preliminary(files, url="https://www.linkedin.com/jobs/view/88888"):
    from gmail_alerts import Alert
    from lead_recovery import partial_lead, sources

    card = Alert("msg", "date", "linkedin", url, JOB.title, JOB.company, "New York")
    row = partial_lead(card, -50, "Review")
    sources(row, cards=[card])
    row.update({"Notes": "retain", "Fit rating": RATINGS[1]})
    with closing(sqlite3.connect(files[2])) as db, db:
        db.execute("INSERT INTO leads VALUES(-50,?,NULL)", (json.dumps(row),))
    return row


def _saved(files):
    with closing(worker.readonly(files[2])) as db:
        return json.loads(
            db.execute("SELECT fields FROM leads WHERE job_id=-50").fetchone()[0]
        )


def test_high_confidence_progression(files):
    from lead_bank import lead_entry

    old = _preliminary(files)
    job = replace(JOB, description=JOB.description * 3)
    result = scan(files, job)
    assert (
        result["enriched"] == 1
        and result["neural"] == result["preliminary_skipped"] == 0
    )
    row = _saved(files)
    assert row["Enrichment confidence"] == "high"
    assert row["Evaluation"] == "full" and row["Application queue"] == "High priority"
    assert (
        row["Application URL"] == old["Application URL"]
        and row["Employer URL"] == job.url
    )
    for k in ("Notes", "Fit rating", "Job Scout ID", "Gmail alerts", "Alert defaults"):
        assert row[k] == old[k]
    label = lead_entry(row, "Priority")[0]
    assert all(s in label for s in ("Limited Information", "Website", "Email"))
    with patch.object(daily.Settings, "assess", side_effect=AssertionError) as assess:
        scan(files, job)
        assess.assert_not_called()
    assert row == _saved(files)
    changed = replace(
        job, description=job.description + " Additional scientific responsibilities."
    )
    scan(files, changed)
    updated = _saved(files)
    assert updated["Original description"] == changed.description
    assert updated["Enrichment confidence"] == "high"
    with closing(sqlite3.connect(files[2])) as db, db:
        updated["Application URL"] = job.url
        db.execute("UPDATE leads SET fields=? WHERE job_id=-50", (json.dumps(updated),))
    scan(files, changed)
    confirmed = _saved(files)
    assert confirmed["Enrichment confidence"] == "confirmed"
    assert confirmed["Original discovery URL"] == old["Application URL"]
    assert "Limited Information" not in lead_entry(confirmed, "Priority")[0]
    with closing(worker.readonly(files[2])) as db:
        assert db.execute("SELECT count(*) FROM leads WHERE job_id<0").fetchone() == (
            1,
        )


@pytest.mark.parametrize(
    "case",
    [
        "missing",
        "short",
        "conflict",
        "degree",
        "year",
        "location",
        "stale",
        "competing",
        "application",
        "failure",
    ],
)
def test_enrichment_withheld(files, case):
    old = _preliminary(files)
    job = replace(JOB, description=JOB.description * 3)
    if case == "missing":
        job = replace(job, location=None)
    if case == "short":
        job = JOB
    if case == "conflict":
        job = replace(job, title="Senior " + JOB.title)
    if case == "degree":
        job = replace(job, title=JOB.title + " - PhD")
    if case == "year":
        job = replace(job, title=JOB.title + " 2027")
    if case == "location":
        job = replace(job, location="London")
    if case == "application":
        with closing(sqlite3.connect(files[1])) as db, db:
            db.execute(
                "UPDATE applications SET company=?,position=?", (job.company, job.title)
            )
    more = (
        [replace(job, job_id="other", url="https://example.org/other")]
        if case == "competing"
        else []
    )
    if case == "failure":
        with patch.object(daily.Settings, "assess", side_effect=ValueError):
            scan(files, job)
    else:
        scan(files, job, *more, failed=case == "stale")
    assert _saved(files) == old


def test_enrichment_only_confirmation_and_neural_fallback(files):
    from gmail_discovery import Batch
    from lead_bank import lead_entry

    old = _preliminary(files, JOB.url)
    job = replace(JOB, description=JOB.description * 3)
    extra = Batch(extra=[job], complete_boards={(job.source, job.board_id)})
    with (
        patch("gmail_discovery.optional", return_value=extra),
        patch.object(
            worker.web_shadow,
            "batch",
            return_value=[worker.web_shadow.metadata("timeout")],
        ),
    ):
        scan(files)
    saved = _saved(files)
    assert saved["Enrichment confidence"] == "confirmed" and saved["Technical fit"]
    assert saved["Discovery sources"] == old["Discovery sources"] == "Email"
    assert "Limited Information" not in lead_entry(saved, "Priority")[0]
    assert json.loads(saved["Neural shadow"])["fallback"] == "timeout"


def test_enrichment_rolls_back(files):
    old = _preliminary(files)
    with closing(sqlite3.connect(files[2])) as db, db:
        db.execute("""CREATE TRIGGER stop BEFORE UPDATE ON leads WHEN NEW.job_id=-50
            BEGIN SELECT RAISE(ABORT,'rollback'); END""")
    with pytest.raises(sqlite3.IntegrityError):
        scan(files, replace(JOB, description=JOB.description * 3))
    assert _saved(files) == old


@pytest.mark.parametrize(
    "reason",
    [
        "Not interested",
        "Other",
        "Dismissed by reviewer",
        "Applied",
        "Temporarily unavailable",
        "Confirmed closed",
        "Unknown history",
    ],
)
def test_cross_source_archive_policy(files, reason):
    old = _preliminary(files)
    archived = old | {
        "Archive reason": reason,
        "Archived UTC": "2026-01-01",
        "Job title": JOB.title + " (USA)",
    }
    with closing(sqlite3.connect(files[2])) as db, db:
        db.execute(
            "UPDATE leads SET fields=? WHERE job_id=-50", (json.dumps(archived),)
        )
    scan(files, JOB)
    expected = reason in {
        "Temporarily unavailable",
        "Confirmed closed",
        "Unknown history",
    }
    assert bool(queues(files[2], files[1])["Priority"]) == expected
    assert _saved(files) == archived
    scan(files, SECOND)
    assert any(
        r["Job title"] == SECOND.title
        for g in queues(files[2], files[1]).values()
        for r in g
    )


def test_reopened_same_url_once(files):
    old = _preliminary(files, JOB.url)
    with closing(sqlite3.connect(files[2])) as db, db:
        db.execute(
            "UPDATE leads SET fields=? WHERE job_id=-50",
            (json.dumps(old | {"Archive reason": "Confirmed closed"}),),
        )
    result = scan(files, JOB)
    assert result["priority"] == 0 and result["reopened"] == result["reconsidered"] == 1
    assert scan(files, JOB)["reopened"] == 0
    row = _saved(files)
    assert (
        json.loads(row["Prior automatic archive"])["Archive reason"]
        == "Confirmed closed"
    )
    assert row["Notes"] == old["Notes"] and row["Fit rating"] == old["Fit rating"]
    assert [r["Job Scout ID"] for r in queues(files[2])["Priority"]] == ["-50"]


def test_unsuitable_enrichment_preserves_record(files):
    old = _preliminary(files)
    job = replace(
        JOB, description=JOB.description * 3 + " We do not offer visa sponsorship."
    )
    scan(files, job)
    row = _saved(files)
    assert row["Enrichment excluded"] == "yes"
    assert row["Fit rating"] == old["Fit rating"] and not row["Archive reason"]
    assert all(
        r["Job Scout ID"] != "-50"
        for g in queues(files[2], files[1]).values()
        for r in g
    )


def test_downgrade_respects_override(files):
    _preliminary(files)
    job = replace(JOB, description=JOB.description * 3)
    scan(files, job)
    assess = daily.Settings.assess

    def review(settings, job):
        return replace(
            assess(settings, job), queue="review", reason="Verify experience"
        )

    with patch.object(daily.Settings, "assess", review):
        scan(files, replace(job, description=job.description + " More research."))
        assert _saved(files)["Application queue"] == "Worth reviewing"
        assert _saved(files)["Qualification check"] == "Verify experience"
        with closing(sqlite3.connect(files[2])) as db, db:
            db.execute(
                """UPDATE leads SET fields=json_set(fields,'$."Web queue"','Priority') WHERE job_id=-50"""
            )
        scan(files, replace(job, description=job.description + " More analysis."))
        assert queues(files[2], files[1])["Priority"][0]["Job Scout ID"] == "-50"


def test_partial_feed_cannot_prove_uniqueness(files):
    old = _preliminary(files)
    job = replace(JOB, description=JOB.description * 3)
    with patch.object(
        worker,
        "retrieve",
        return_value=[(COMPANY, FetchResult((job,), "partial", 2, 1))],
    ):
        settings = daily.load_settings(
            argparse.Namespace(
                profile=ROOT / "examples/profile.example.toml",
                search=ROOT / "examples/search.example.toml",
                priority=None,
            )
        )
        worker.discover(*files, [COMPANY], settings)
    assert old == _saved(files)


def test_manual_archive_hides_existing_cross_source_copy(files):
    old = _preliminary(files)
    other = old | {
        "Job Scout ID": "-51",
        "Application URL": JOB.url,
        "Source keys": "[]",
        "Job title": JOB.title + " (U.S.)",
        "Location": "Elsewhere",
    }
    with closing(sqlite3.connect(files[2])) as db, db:
        db.execute("INSERT INTO leads VALUES(-51,?,NULL)", (json.dumps(other),))
    archive_lead(files[2], old, "Not interested")
    assert not any(
        r["Job Scout ID"] == "-51" for r in queues(files[2], files[1])["Review"]
    )


@pytest.mark.parametrize(
    ("title", "body", "employment"),
    [
        ("Quant Researcher 2027", "Class of 2026", ""),
        ("Research Scientist PhD", "Master's only", ""),
        ("Full-time ML Researcher", "Research", "Contract"),
    ],
)
def test_explicit_employer_conflicts(title, body, employment):
    assert worker.enrichment.conflicting_details(
        {"Job title": title},
        replace(JOB, title=title, description=body, employment_type=employment),
    )


@pytest.mark.parametrize(
    "reason", ["Temporarily unavailable", "Expired", "Not interested", "Applied"]
)
def test_feed_presence_does_not_reopen(files, reason):
    old = _preliminary(files, JOB.url)
    with closing(sqlite3.connect(files[2])) as db, db:
        db.execute(
            "UPDATE leads SET fields=? WHERE job_id=-50",
            (json.dumps(old | {"Archive reason": reason}),),
        )
    for _ in range(2):
        result = scan(files, JOB)
        assert result["reconsidered"] == result["priority"] == result["review"] == 0
    assert _saved(files)["Archive reason"] == reason
    with closing(worker.readonly(files[2])) as db:
        assert db.execute("select count(*) from leads").fetchone() == (5,)


def test_verified_availability_requires_normal_screening(files):
    old = _preliminary(files, JOB.url)
    with closing(sqlite3.connect(files[2])) as db, db:
        db.execute(
            "UPDATE leads SET fields=? WHERE job_id=-50",
            (
                json.dumps(
                    old
                    | {
                        "Archive reason": "Temporarily unavailable",
                        "Archived UTC": "2026-01-01",
                    }
                ),
            ),
        )
    check = {"-50": {"state": "Active", "checked": "2026-01-02", "url": JOB.url}}
    with patch.object(worker.web_archives, "checks", return_value=check):
        result = scan(
            files,
            replace(
                JOB,
                location="Paris, France",
                description="French citizenship required.",
            ),
        )
        assert result["reconsidered"] == 1 and result["reopened"] == 0
        assert _saved(files)["Archive reason"] == "Temporarily unavailable"
        assert scan(files, JOB)["reopened"] == 1
        assert scan(files, JOB)["reopened"] == 0


def test_archive_skip_and_failure_counters(files):
    _preliminary(files)
    result = scan(files)
    assert result["preliminary_skipped"] == 1
    assert result["existing_fallbacks"] == result["inference_failures"] == 0
    assert worker.inference_failure(json.dumps({"fallback": "shadow timeout"}))
    assert not worker.inference_failure(
        json.dumps({"fallback": "no qualification groups"})
    )


def test_reconcile_copy_only(files):
    from dataclasses import asdict

    import archive_reconciliation as audit

    scan(files, JOB)
    settings = daily.load_settings(
        argparse.Namespace(
            profile=ROOT / "examples/profile.example.toml",
            search=ROOT / "examples/search.example.toml",
            priority=None,
        )
    )
    history = worker.Submissions.load(files[1])
    with (
        closing(worker.readonly(files[2])) as src,
        closing(sqlite3.connect(":memory:")) as db,
        closing(sqlite3.connect(":memory:")) as legacy,
    ):
        src.backup(db)
        legacy.execute("CREATE TABLE jobs(id,source,board,external_id,posting)")
        legacy.execute(
            "INSERT INTO jobs VALUES(55,'lever','example','one',?)",
            (json.dumps(asdict(JOB)),),
        )
        original = json.loads(
            db.execute("SELECT fields FROM leads WHERE job_id=-1").fetchone()[0]
        )
        old = original | {
            "Job Scout ID": "55",
            "Archive reason": "Temporarily unavailable",
            "Checked UTC": "2020-01-01",
            "Archived UTC": "2020-01-02",
            "Application queue": "Archived",
        }
        db.execute("INSERT INTO leads VALUES(55,?,NULL)", (json.dumps(old),))
        db.commit()
        evidence = {
            "55": {
                "state": old["Archive reason"],
                "url": JOB.url,
                "detail": "HTTP 403 / feed present",
                "checked": old["Checked UTC"],
            }
        }
        findings = audit.preview(db, legacy, history, settings, evidence)
        assert len(findings) == 1 and findings[0].action == "suppress"
        with pytest.raises(ValueError, match="in-memory"):
            audit.reconcile_copy(src, findings)
        with db:
            db.execute(
                "UPDATE leads SET fields=? WHERE job_id=-1",
                (json.dumps(original | {"Notes": "keep"}),),
            )
        assert (
            audit.preview(db, legacy, history, settings, evidence)[0].action
            == "inspect"
        )
        with pytest.raises(ValueError, match="Stale"):
            audit.reconcile_copy(db, findings)
        with db:
            db.execute(
                "UPDATE leads SET fields=? WHERE job_id=-1", (findings[0].snapshots[1],)
            )
        assert audit.reconcile_copy(db, findings) == 1
        assert audit.reconcile_copy(db, findings) == 0 and not audit.preview(
            db, legacy, history, settings, evidence
        )
        assert (
            json.loads(
                db.execute("SELECT fields FROM leads WHERE job_id=55").fetchone()[0]
            )
            == old
        )
        saved = json.loads(
            db.execute("SELECT fields FROM leads WHERE job_id=-1").fetchone()[0]
        )
        assert original.items() <= saved.items() and saved["Duplicate of"] == "55"


def test_submitted_role_blocks_confirmed_return(files):
    old = _preliminary(files, JOB.url)
    with closing(sqlite3.connect(files[2])) as db, db:
        db.execute(
            "UPDATE leads SET fields=? WHERE job_id=-50",
            (json.dumps(old | {"Archive reason": "Confirmed closed"}),),
        )
    with closing(sqlite3.connect(files[1])) as db, db:
        db.execute(
            "UPDATE applications SET company=?,position=?", (JOB.company, JOB.title)
        )
    assert scan(files, JOB)["reconsidered"] == 0
    assert _saved(files)["Archive reason"] == "Confirmed closed"


def test_efinancial_recovery_application_and_replay(files):
    import base64

    from gmail_alerts import Alert, extract
    from gmail_diagnostics import inspect
    from gmail_discovery import Batch, collect

    legacy, apps, leads = files
    provider = "efinancialcareers"
    urls = [
        f"https://www.efinancialcareers.com/jobs-Research_Scientist.id{100 + i}"
        for i in range(2)
    ]
    with closing(sqlite3.connect(apps)) as db, db:
        db.execute("UPDATE applications SET job_url=?", (urls[0],))
    before = apps.read_bytes()
    with closing(sqlite3.connect(leads)) as db, db:
        Batch(
            {"retry": [Alert("retry", "date", provider, url, parser=4) for url in urls]}
        ).store(db)
    body = "".join(
        f"Research Scientist\nExample {i}\nChicago, IL\n\nPermanent\n\nApply now: {url}\n"
        for i, url in enumerate(urls)
    )
    cards = extract(
        {
            "mimeType": "text/plain",
            "body": {"data": base64.urlsafe_b64encode(body.encode()).decode()},
        },
        provider,
        "retry",
        "date",
    )
    with (
        patch("gmail_discovery.scan", return_value=({"retry": cards}, 1, 0)),
        patch("gmail_discovery.retrieve", return_value=[]),
    ):
        batch = collect(legacy.parent, leads, [])
    with patch("gmail_discovery.optional", return_value=batch):
        summary = scan(files)
    assert summary["gmail_preliminary"] == 1
    assert summary["gmail_priority"] + summary["gmail_review"] == 1
    report = inspect(leads, provider=provider, summary=True)
    assert report["counts"]["application_duplicates"] == 1
    assert report["recorded_run_totals"]["preliminary_evaluations"] == 1
    with patch("gmail_discovery.optional", return_value=Batch({"retry": cards}, 1)):
        again = scan(files)
        assert again["gmail_review"] == again["gmail_priority"] == 0
    with closing(worker.readonly(leads)) as db:
        records = [
            json.loads(raw)
            for (raw,) in db.execute("SELECT fields FROM leads WHERE job_id<0")
        ]
    assert len(records) == 1 and records[0]["Application URL"] == urls[1]
    assert records[0]["Discovery sources"] == "Email" and apps.read_bytes() == before


@pytest.mark.parametrize("case", ["submitted", "archive", "geo", "feedback", "enrich"])
def test_indeed_recovery(files, case):
    from gmail_alerts import PARSER, Alert
    from gmail_discovery import Batch
    from gmail_indeed import PREFIX, VERSION
    from lead_recovery import partial_lead, sources

    _, apps, path = files
    old = Alert("msg", "date", "indeed", PREFIX + "abc1", JOB.title, parser=PARSER)
    lead = partial_lead(old, -50, "Review")
    sources(lead, cards=[old])
    lead.update({"Notes": "retain", "Fit rating": RATINGS[1]})
    if case == "feedback":
        lead["Web queue"] = "Review"
    if case == "submitted":
        with closing(sqlite3.connect(apps)) as db, db:
            db.execute(
                "update applications set company=?,position=?", (JOB.company, JOB.title)
            )
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("insert into leads values(-50,?,NULL)", (json.dumps(lead),))
        Batch({"msg": [old]}).store(db)
        if case == "archive":
            archived = partial_lead(
                replace(old, employer=JOB.company, url=PREFIX + "other"), -51, "Review"
            )
            archived["Archive reason"] = "Not interested"
            db.execute("insert into leads values(-51,?,NULL)", (json.dumps(archived),))
    before = apps.read_bytes()
    card = replace(
        old,
        employer=JOB.company,
        location="London, United Kingdom" if case == "geo" else "New York, NY",
        indeed_version=VERSION,
    )
    jobs = [replace(JOB, description=JOB.description * 3)] if case == "enrich" else []
    for _ in range(2):
        with patch("gmail_discovery.optional", return_value=Batch({"msg": [card]}, 1)):
            scan(files, *jobs)
        row = _saved(files)
        assert row["Employer"] == JOB.company and row["Location"] == card.location
        assert row["Notes"] == "retain" and row["Fit rating"] == RATINGS[1]
        assert row["Application URL"] == old.url and row["Job Scout ID"] == "-50"
        assert len(json.loads(row["Previous alert defaults"])) == 1
        assert json.loads(row["Gmail alerts"])[0]["employer"] == JOB.company
        active = [
            r["Job Scout ID"]
            for g, rows in queues(path, apps).items()
            if g != "Unclassified"
            for r in rows
        ]
        assert ("-50" in active) == (case in {"feedback", "enrich"})
        if case == "feedback":
            assert row["Web queue"] == "Review"
        if case == "enrich":
            assert row["Enrichment confidence"] == "high"
        assert apps.read_bytes() == before


def test_glassdoor_protections(files):
    from gmail_alerts import PARSER, Alert
    from gmail_discovery import Batch
    from lead_bank import lead_entry
    from lead_recovery import partial_lead

    _, apps, path = files
    cards = [
        Alert(
            "mail",
            "date",
            "glassdoor",
            f"https://www.glassdoor.com/partner/jobListing.htm?jobListingId={1000000000000 + i}",
            JOB.title,
            c,
            "Chicago, IL",
            parser=PARSER,
            glassdoor_version=1,
        )
        for i, c in enumerate(["Submitted", "Archived", "Open", "Open"])
    ]
    with closing(sqlite3.connect(apps)) as db, db:
        db.execute(
            "update applications set job_url='https://www.glassdoor.com/job-listing/demo?jl=1000000000000'"
        )
    with closing(sqlite3.connect(path)) as db, db:
        archived = partial_lead(
            replace(cards[1], url="https://example.org/other"), -10, "Review"
        )
        archived["Archive reason"] = "Not interested"
        db.execute("insert into leads values(-10,?,NULL)", (json.dumps(archived),))
    for attempt in range(2):
        with patch("gmail_discovery.optional", return_value=Batch({"mail": cards}, 1)):
            result = scan(files)
        assert result["gmail_priority"] + result["gmail_review"] == 1 - attempt
        visible = [
            (g, r)
            for g, rows in queues(path, apps).items()
            for r in rows
            if r["Job Scout ID"].startswith("-")
        ]
        ((group, row),) = visible
        assert row["Employer"] == "Open"
        assert all(
            word in lead_entry(row, group)[0]
            for word in ("Email", "Limited Information")
        )
        with closing(worker.readonly(path)) as db:
            assert (
                json.loads(
                    db.execute("select fields from leads where job_id=-10").fetchone()[
                        0
                    ]
                )
                == archived
            )
            assert db.execute("select count(*) from gmail_postings").fetchone() == (4,)


def test_efinancial_aligned_protected_roles(files):
    from gmail_discovery import Batch
    from gmail_efinancial import metadata
    from lead_recovery import partial_lead

    _, apps, path = files
    title = "Research Scientist | Optimization"
    cards = [
        metadata(
            [title, company, "Chicago, IL"],
            f"https://www.efinancialcareers.com/jobs-Research_Scientist_Optimization.id{100 + i}",
            "digest",
            "date",
            set(),
        )
        for i, company in enumerate(("Submitted Ltd", "Archived Ltd"))
    ]
    with closing(sqlite3.connect(apps)) as db, db:
        db.execute(
            "UPDATE applications SET company=?,position=?", ("Submitted Ltd", title)
        )
    before = apps.read_bytes()
    archived = partial_lead(
        replace(cards[1], url="https://example.org/prior"), -20, "Review"
    )
    archived.update({"Archive reason": "Not interested", "Notes": "retain"})
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("INSERT INTO leads VALUES(-20,?,NULL)", (json.dumps(archived),))
    with patch("gmail_discovery.optional", return_value=Batch({"digest": cards}, 1)):
        result = scan(files)
    assert (
        result["gmail_priority"]
        == result["gmail_review"]
        == result["gmail_preliminary"]
        == 0
    )
    assert apps.read_bytes() == before
    with closing(worker.readonly(path)) as db:
        assert [
            json.loads(raw)
            for (raw,) in db.execute("SELECT fields FROM leads WHERE job_id<0")
        ] == [archived]
        assert db.execute(
            "SELECT count(*) FROM gmail_postings WHERE outcome='application duplicate'"
        ).fetchone() == (2,)


def _held(files):
    from gmail_alerts import Alert
    from gmail_discovery import Batch

    card = Alert(
        "msg",
        "date",
        "linkedin",
        "https://www.linkedin.com/jobs/view/912345",
        "Applied Researcher",
        JOB.company,
        "New York",
    )
    with patch(
        "gmail_discovery.optional", return_value=Batch(messages={"msg": [card]})
    ):
        assert scan(files)["waiting"] == 1
    return replace(JOB, title=card.title, description=JOB.description * 3)


def test_reconsider_held(files, monkeypatch):
    monkeypatch.setattr(worker, "RECONSIDER", True)
    job = _held(files)
    bad = replace(
        job, description=job.description + " We do not offer visa sponsorship."
    )
    assert scan(files, bad)["returned"] == 0
    with patch.object(daily.Settings, "assess", side_effect=AssertionError):
        assert scan(files, bad)["priority"] == 0
    result = scan(files, job)
    assert result["returned"] == result["priority"] == 1
    row = queues(files[2], files[1])["Priority"][0]
    assert row["Original description"] == job.description
    assert row["Enrichment confidence"] == "high"
    assert row["Employer URL"] == job.url
    assert "linkedin" in row["Application URL"]
    assert scan(files, job)["priority"] == 0


def test_return_hidden(files, monkeypatch):
    monkeypatch.setattr(worker, "RECONSIDER", True)
    old = _preliminary(files)
    job = replace(JOB, description=JOB.description * 3)
    scan(
        files,
        replace(
            job, description=job.description + " We do not offer visa sponsorship."
        ),
    )
    assert _saved(files)["Enrichment excluded"] == "yes"
    scan(files, job)
    assert queues(files[2], files[1])["Priority"][0]["Job Scout ID"] == "-50"
    assert _saved(files)["Notes"] == old["Notes"]


@pytest.mark.parametrize("block", ["applied", "archive", "linked", "dismissed"])
def test_reconsider_honors_protection(files, monkeypatch, block):
    monkeypatch.setattr(worker, "RECONSIDER", True)
    old = _preliminary(files)
    job = replace(JOB, description=JOB.description * 3)
    scan(
        files,
        replace(
            job, description=job.description + " We do not offer visa sponsorship."
        ),
    )
    if block == "applied":
        with closing(sqlite3.connect(files[1])) as db, db:
            db.execute(
                "UPDATE applications SET company=?,position=?", (JOB.company, JOB.title)
            )
    else:
        row = _saved(files)
        if block == "archive":
            row.update(
                {"Archive reason": "Not interested", "Archived UTC": "2026-01-01"}
            )
        if block == "dismissed":
            row["Lead status"] = "Dismissed"
        with closing(sqlite3.connect(files[2])) as db, db:
            db.execute(
                "UPDATE leads SET fields=?,application_ref=? WHERE job_id=-50",
                (json.dumps(row), "a" if block == "linked" else None),
            )
    before = _saved(files)
    result = scan(files, job)
    assert result["returned"] == result["priority"] == result["review"] == 0
    assert before == _saved(files) and before["Notes"] == old["Notes"]


def test_reconsider_known_employer(files, monkeypatch):
    monkeypatch.setattr(worker, "RECONSIDER", True)
    job = _held(files)
    with closing(sqlite3.connect(files[0])) as db, db:
        db.execute("ALTER TABLE jobs ADD COLUMN queue TEXT DEFAULT 'review'")
        db.execute("ALTER TABLE jobs ADD COLUMN feedback TEXT DEFAULT 'unseen'")
        db.execute("ALTER TABLE jobs ADD COLUMN application TEXT DEFAULT 'none'")
        db.execute("UPDATE jobs SET external_id=?,feedback='dismissed'", (job.job_id,))
    assert scan(files, job)["priority"] == 0
    with closing(sqlite3.connect(files[0])) as db, db:
        db.execute("UPDATE jobs SET feedback='unseen'")
    assert scan(files, job)["priority"] == 1
    assert scan(files, job)["priority"] == 0


@pytest.mark.parametrize("change", ["model", "skills", "rules"])
def test_reconsider_material_change(files, monkeypatch, change):
    import web_reconsider as retry

    monkeypatch.setattr(worker, "RECONSIDER", True)
    job = _held(files)
    assess = daily.Settings.assess
    with patch.object(
        daily.Settings,
        "assess",
        lambda self, j: replace(assess(self, j), queue="audit"),
    ):
        assert scan(files, job)["priority"] == 0
    with (
        patch.object(daily.Settings, "assess", side_effect=AssertionError),
        patch.object(retry, "decide", side_effect=AssertionError),
    ):
        scan(files, job)
    if change == "model":
        monkeypatch.setattr(worker.web_shadow, "state", lambda _: {"active": "a" * 64})
    elif change == "skills":
        with closing(sqlite3.connect(files[0])) as db, db:
            db.execute("CREATE TABLE skill_inventory(id)")
        monkeypatch.setattr(
            retry.skill_bank,
            "load_skills",
            lambda _: [
                retry.skill_bank.Skill(
                    "test", "Python", "Example", "advanced", "working", (), True, True
                )
            ],
        )
    else:
        monkeypatch.setattr(retry, "RULES", "test-next")
    assert scan(files, job)["returned"] == 1


def test_reconsider_atomic(files, monkeypatch):
    monkeypatch.setattr(worker, "RECONSIDER", True)
    job = _held(files)
    with (
        patch.object(worker.retry.Replay, "save", side_effect=sqlite3.OperationalError),
        pytest.raises(sqlite3.OperationalError),
    ):
        scan(files, job)
    assert scan(files, job)["returned"] == 1


def test_reconsider_recovered_location(files, monkeypatch):
    from gmail_alerts import Alert
    from gmail_discovery import Batch

    monkeypatch.setattr(worker, "RECONSIDER", True)
    card = Alert(
        "msg",
        "date",
        "linkedin",
        "https://www.linkedin.com/jobs/view/912345",
        "Applied Researcher",
        JOB.company,
        "",
    )
    job = replace(JOB, title=card.title, description=JOB.description * 3)
    with closing(sqlite3.connect(files[0])) as db, db:
        db.execute("ALTER TABLE jobs ADD COLUMN queue TEXT DEFAULT 'review'")
        db.execute("ALTER TABLE jobs ADD COLUMN feedback TEXT DEFAULT 'unseen'")
        db.execute("ALTER TABLE jobs ADD COLUMN application TEXT DEFAULT 'none'")
        db.execute("UPDATE jobs SET external_id=?", (job.job_id,))
    with patch(
        "gmail_discovery.optional", return_value=Batch(messages={"msg": [card]})
    ):
        assert scan(files, job)["returned"] == 0
    better = replace(card, location="New York", message="updated")
    with patch(
        "gmail_discovery.optional", return_value=Batch(messages={"updated": [better]})
    ):
        assert scan(files, job)["returned"] == 1
    row = queues(files[2], files[1])["Priority"][0]
    assert len(json.loads(row["Gmail alerts"])) == 2


def test_reconsider_review(files, monkeypatch):
    monkeypatch.setattr(worker, "RECONSIDER", True)
    job = _held(files)
    result = scan(
        files, replace(job, description=job.description.replace("Early career.", ""))
    )
    assert result["returned"] == result["review"] == 1
    assert result["priority"] == 0


def test_reconsider_no_approval(files, monkeypatch):
    monkeypatch.setattr(worker, "RECONSIDER", False)
    with patch.object(worker.retry, "Replay", side_effect=AssertionError):
        scan(files)
    with closing(worker.readonly(files[2])) as db:
        assert not db.execute("PRAGMA table_info(reconsider_cache)").fetchone()


@pytest.mark.parametrize(
    "case", ["audit", "feedback", "application", "partial", "short", "review"]
)
def test_reconsider_legacy_feed(files, monkeypatch, case):
    monkeypatch.setattr(worker, "RECONSIDER", True)
    with closing(sqlite3.connect(files[0])) as db, db:
        db.execute("ALTER TABLE jobs ADD COLUMN queue TEXT DEFAULT 'audit'")
        db.execute("ALTER TABLE jobs ADD COLUMN feedback TEXT DEFAULT 'unseen'")
        db.execute("ALTER TABLE jobs ADD COLUMN application TEXT DEFAULT 'none'")
        db.execute("UPDATE jobs SET external_id=?", (JOB.job_id,))
        if case == "feedback":
            db.execute("UPDATE jobs SET feedback='dismissed'")
        if case == "application":
            db.execute("UPDATE jobs SET application='applied'")
        if case == "review":
            db.execute("UPDATE jobs SET queue='review'")
    job = replace(JOB, description="short" if case == "short" else JOB.description * 3)
    if case == "partial":
        settings = daily.load_settings(
            argparse.Namespace(
                profile=ROOT / "examples/profile.example.toml",
                search=ROOT / "examples/search.example.toml",
                priority=None,
            )
        )
        with patch.object(
            worker,
            "retrieve",
            return_value=[(COMPANY, FetchResult((job,), "partial", 1, 0))],
        ):
            result = worker.discover(*files, [COMPANY], settings)
    else:
        result = scan(files, job)
    assert result["priority"] == result["returned"] == int(case == "audit")
    assert result["review"] == 0
