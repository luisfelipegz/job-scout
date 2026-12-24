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
SECOND = replace(JOB, job_id="two", url="https://example.org/two", location=None)


@pytest.fixture
def files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path, Path]:
    monkeypatch.setattr(worker, "BOARDS", (("lever", "example"),))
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
        "priority": 1,
        "review": 1,
        "known": 6,
        "neural": 0,
        "fallbacks": 2,
        "existing_scored": 0,
        "existing_fallbacks": 1,
        "errors": [],
    }
    groups = queues(leads)
    assert len(groups["Priority"]) == 1
    assert [r["Job Scout ID"] for r in groups["Review"]] == ["-2", "1"]
    assert scan(files, *jobs)["known"] == 8
    archive_lead(leads, groups["Priority"][0], "Other")
    assert scan(files, JOB, SECOND)["known"] == 2
    assert not queues(leads)["Priority"]
    with closing(sqlite3.connect(leads)) as db:
        assert db.execute("SELECT * FROM leads WHERE job_id>0").fetchall() == old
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
    other = replace(SECOND, requisition_id="R2")
    blocked = replace(
        JOB,
        job_id="blocked",
        url="https://example.org/blocked",
        description=f"{JOB.description} We do not offer visa sponsorship.",
    )
    result = scan(files, JOB, other, blocked)
    assert result["known"] == 1
    assert result["priority"] == 0 and result["review"] == 1
    assert queues(files[2])["Review"][0]["Source job ID"] == "two"
    assert files[1].read_bytes() == before


def test_hybrid_slots_and_existing_overrides(files: tuple[Path, Path, Path]) -> None:
    import web_shadow
    from lead_bank import update_lead

    jobs = [
        replace(
            JOB,
            job_id=str(i),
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
    assert result["known"] == 2
    with closing(sqlite3.connect(files[2])) as db:
        assert {
            json.loads(raw)["Source requisition ID"]
            for (raw,) in db.execute("SELECT fields FROM leads WHERE job_id < 0")
        } == {"R1", "R2"}
        assert (
            json.loads(
                db.execute("SELECT fields FROM leads WHERE job_id=4").fetchone()[0]
            )["Archive reason"]
            == "Other"
        )
