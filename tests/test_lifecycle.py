"""Local lifecycle tests use temporary databases and fictional postings."""

import sqlite3
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import pytest

from job_scout import lifecycle, registry, storage
from job_scout.calibration.specialist import shadow
from job_scout.config import Company
from job_scout.daily import Settings, daily
from job_scout.eligibility import Status
from job_scout.expansion.options import Access
from job_scout.models import FetchResult, JobPosting
from job_scout.preferences import Constraints, Search
from job_scout.priority import Policy
from job_scout.profile import load_profile
from job_scout.providers import PROVIDERS
from job_scout.screening import contract

BASE = JobPosting(
    "lever",
    "test",
    "abc",
    "Example University",
    "Research Scientist",
    "https://example.org/job",
    "Chicago, IL",
    "Machine learning research, PhD, statistics, Python, PyTorch, modeling and optimization.",
)
COMPANY = Company(BASE.company, "test", "lever")
SET = Settings(
    load_profile(Path("examples/profile.example.toml")),
    Search(exclude_institutional_postdocs=True),
    Policy(),
    "v1",
    access=Access(False, False, True, False, False),
)


@pytest.mark.parametrize(
    "title,extra",
    [
        ("Data Scientist (Contract)", ""),
        ("ML Intern", "Must be currently enrolled in a graduate degree."),
        ("Postdoctoral Fellow", ""),
        ("Research Scientist", "This role is a temporary contract."),
        ("Research Scientist", "US citizens only."),
        ("Research Scientist", "Active security clearance required."),
        ("Research Scientist", "No F-1 OPT."),
    ],
)
def test_screen(title: str, extra: str) -> None:
    job = replace(BASE, title=title, description=f"{BASE.description} {extra}")
    row = SET.assess(job)
    assert row.queue == "audit" and row.reason
    assert row.fit.score is not None


def test_signals() -> None:
    assert contract(replace(BASE, employment_type="Contract"))
    assert not contract(
        replace(BASE, description="Work alongside government contractors.")
    )
    assert not contract(replace(BASE, title="Contract Manager"))
    for text in (
        "ITAR may apply.",
        "H-1B sponsorship available.",
        "We do not offer visa sponsorship.",
        "Accepts STEM OPT.",
    ):
        row = replace(
            SET, search=Search(constraints=Constraints(needs_sponsorship=True))
        ).assess(replace(BASE, description=f"{BASE.description} {text}"))
        assert row.priority.authorization.status == Status.UNKNOWN
        assert row.queue != "audit"
    assert (
        SET.assess(
            replace(BASE, title="Postdoctoral Fellow", company="Fictional Inc.")
        ).queue
        != "audit"
    )


def scan(db: sqlite3.Connection, job: JobPosting, settings: Settings = SET) -> str:
    with patch.dict(
        PROVIDERS, {"lever": lambda *_: FetchResult((job,), "complete", 1, 0)}
    ):
        return daily(db, [COMPANY], settings, False)[0]


def test_repeated_and_changed(tmp_path: Path) -> None:
    path = tmp_path / "local.db"
    with storage.database(path, create=True) as db:
        scan(db, BASE)
        storage.track(db, 1, "skipped", None, None, reason="timing")
        with patch.object(
            Settings, "assess", side_effect=AssertionError("duplicate assessment")
        ):
            scan(db, BASE)
            daily(db, [COMPANY], SET, True)
        scan(
            db,
            replace(
                BASE,
                description=BASE.description + " Updated benefits."
                if BASE.description
                else None,
            ),
        )
        scan(db, BASE, replace(SET, signature="changed"))
        assert db.execute("SELECT count(*) FROM evaluations").fetchone()[0] == 3
        assert tuple(db.execute("SELECT action,reason FROM decisions").fetchone()) == (
            "skipped",
            "timing",
        )
        assert db.execute("SELECT feedback FROM jobs").fetchone()[0] == "skipped"
        assert lifecycle.summary(db, {1: 1}) == "skipped | timing | 1"
        assert not lifecycle.second(db, {1: 1})
    with storage.database(path) as db:
        assert db.execute("SELECT count(*) FROM evaluations").fetchone()[0] == 3
        assert not db.execute("PRAGMA foreign_key_check").fetchall()


def test_reconsider_once(tmp_path: Path) -> None:
    blocked = replace(BASE, description=f"{BASE.description} US citizens only.")
    with storage.database(tmp_path / "a.db", create=True) as db:
        scan(db, blocked)
        storage.track(db, 1, "skipped", None, None, reason="eligibility")
        assert "Second Look" in scan(db, BASE)
        assert "Second Look" not in scan(db, BASE)
        assert lifecycle.second(db, {1: 1})
        scan(db, blocked)
        assert not lifecycle.second(db, {1: 1})
        assert "Second Look" not in scan(db, BASE)
        storage.track(db, 1, "skipped", None, None, reason="eligibility")
        assert not lifecycle.second(db, {1: 1})
        assert db.execute("select count(*) from decisions").fetchone()[0] == 2


def test_decline_and_application(tmp_path: Path) -> None:
    with storage.database(tmp_path / "a.db", create=True) as db:
        scan(db, BASE)
        storage.track(db, 1, "not_interested", None, "avoid", reason="preference")
        changed = replace(BASE, description=f"{BASE.description} Benefits changed.")
        assert "Second Look" not in scan(db, changed)
        storage.track(db, 1, None, "applied", None)
        scan(db, BASE)
        assert tuple(
            db.execute("select application,feedback from jobs").fetchone()
        ) == ("applied", "not_interested")
        assert not lifecycle.second(db, {1: 1})


def test_identity_and_rejection(tmp_path: Path) -> None:
    with storage.database(tmp_path / "a.db", create=True) as db:
        a = replace(BASE, requisition_id="abc")
        scan(db, a)
        storage.track(db, 1, "not_qualified", None, None, reason="technical")
        b = replace(a, source="ashby", url="https://example.org/b")

        def again(job: JobPosting) -> str:
            with patch.dict(
                PROVIDERS,
                {
                    "lever": lambda *_: FetchResult((a,), "complete", 1, 0),
                    "ashby": lambda *_: FetchResult((job,), "complete", 1, 0),
                },
            ):
                return daily(
                    db, [COMPANY, replace(COMPANY, provider="ashby")], SET, False
                )[0]

        assert "#2 [new]" not in again(b)
        assert registry.link(db)[0] == {1: 1, 2: 1}
        again(replace(b, title="Principal Scientist"))
        assert registry.link(db)[0] == {1: 1, 2: 2}
        assert (
            db.execute("select feedback from jobs where id=1").fetchone()[0]
            == "not_qualified"
        )


def test_legacy_snapshot(tmp_path: Path) -> None:
    path = tmp_path / "legacy.db"
    with storage.database(path, create=True) as db:
        scan(db, BASE)
        storage.track(db, 1, "interested", "interview", "test")
        db.executescript(
            "DROP TABLE second_look;DROP TABLE decisions;DROP TABLE evaluations;"
        )
    for _ in range(2):
        with storage.database(path) as db:
            assert db.execute("select count(*) from evaluations").fetchone()[0] == 1
            assert db.execute("select count(*) from decisions").fetchone()[0] == 1
            assert (
                db.execute("select application from jobs").fetchone()[0] == "interview"
            )
            assert db.execute("select count(*) from events").fetchone()[0] == 2


@pytest.mark.parametrize(
    "skill",
    [
        "quantum computing",
        "computer vision",
        "robotics",
        "pharmaceutical development",
        "semiconductor fabrication",
        "electron microscopy",
        "production software engineering",
    ],
)
def test_experiment(skill: str) -> None:
    text = f"Must have experience in {skill}."
    assert shadow(text, SET.profile, 90) == (72, [skill])
    assert shadow(text, replace(SET.profile, experience=(skill,)), 90) == (90, [])
    assert shadow(text, SET.profile, 90, True) == (90, [])
    assert shadow(f"Deep expertise in {skill}.", SET.profile, 90) == (72, [skill])
    for optional in [
        f"Preferred qualifications. Deep expertise in {skill}.",
        f"{skill} preferred.",
        f"This role does not require experience in {skill}.",
        f"Must have experience in {skill} or applied math.",
        f"Collaborate with {skill} experts.",
    ]:
        assert shadow(optional, SET.profile, 90) == (90, [])
    assert shadow(text, SET.profile, None) == (None, [])


def test_decision_anchor_threshold(tmp_path: Path) -> None:
    import json

    with storage.database(tmp_path / "threshold.db", create=True) as db:
        scan(db, BASE)
        storage.track(db, 1, "not_qualified", None, None, reason="technical")
        anchor = db.execute("""SELECT e.*,d.action,d.reason decision_reason FROM decisions d
        JOIN evaluations e ON e.id=d.evaluation""").fetchone()
        data = json.loads(db.execute("SELECT assessment FROM jobs").fetchone()[0])
        data["fit"]["score"] += 9
        assert not lifecycle.improvement(anchor, data, "v2", "review")
        data["fit"]["score"] += 1
        assert "Technical fit" in lifecycle.improvement(anchor, data, "v2", "review")
        assert not lifecycle.improvement(anchor, data, "v2", "audit")


def test_contract_and_student_evidence() -> None:
    assert contract(replace(BASE, description="This is a 6-month contract role."))
    assert contract(replace(BASE, title="Contract Manager", employment_type="Contract"))
    job = replace(
        BASE,
        title="Research Intern",
        description="Currently enrolled in a graduate program.",
    )
    assert "student role" in SET.assess(job).reason


def test_second_look_outcome(tmp_path: Path) -> None:
    from job_scout.monitor import outcomes

    with storage.database(tmp_path / "outcome.db", create=True) as db:
        scan(db, replace(BASE, description=f"{BASE.description} US citizens only."))
        storage.track(db, 1, "skipped", None, None, reason="eligibility")
        scan(db, BASE)
        assert outcomes(db, {1: 1}) == {"no subsequent decision": 1, "announced": 1}
        storage.track(db, 1, "interested", None, None)
        storage.track(db, 1, None, "applied", None)
        assert outcomes(db, {1: 1}) == {
            "interested": 1,
            "no subsequent decision": 0,
            "announced": 1,
        }


def test_historical_eligibility_mask(tmp_path: Path) -> None:
    import csv
    import json
    from dataclasses import asdict

    from job_scout.calibration.historical import compare, load

    db = sqlite3.connect(":memory:")
    db.execute("create table observations(day,job,record)")
    data = []
    for k in range(1, 20):
        job = replace(BASE, job_id=str(k), url=f"https://example.org/jobs/{k}")
        db.execute(
            "insert into observations values('day',?,?)",
            (-k, json.dumps({"job": asdict(job)})),
        )
        data.append(
            [
                f"H{k}",
                "historical human review",
                "day",
                job.company,
                job.title,
                job.url,
                0 if k < 4 else 3,
                "" if k < 4 else 3,
                "INELIGIBLE" if k <= 4 else "",
            ]
        )
    path = tmp_path / "labels.csv"
    with path.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(
            [
                "pilot_id",
                "source",
                "review_date_folder",
                "employer",
                "title",
                "url",
                "original_rating",
                "technical_evidence_grade",
                "eligibility",
            ]
        )
        w.writerows(data)
    rows = load(db, path, SET)
    assert len(rows) == 16 and rows[0].key == "H4" and rows[0].grade == 3
    assert "scores changed 0" in compare(rows)
    path.write_text(path.read_text().replace("H4,", "H3,"))
    with pytest.raises(ValueError, match="Duplicate"):
        load(db, path, SET)


def test_passive_evaluation_anchor(tmp_path: Path) -> None:
    from job_scout.calibration.passive import collect, partition

    with storage.database(tmp_path / "feedback.db", create=True) as db:
        scan(db, BASE)
        assert collect(db) == []
        storage.track(db, 1, "skipped", None, "sensitive note")
        storage.track(db, 1, "not_qualified", None, None, reason="technical")
        scan(
            db,
            replace(BASE, description="different requirements"),
            replace(SET, signature="v2"),
        )
        storage.track(db, 1, "interested", None, None)
        storage.track(db, 1, None, "applied", None)
        rows = collect(db)
        assert len(rows) == 4 and rows[0].label is None
        assert (
            rows[1].snapshot["inputs"] == "v1" and rows[1].snapshot["model"] == "fit-v3"
        )
        assert rows[1].snapshot["technical"]["skill:python"] == 1
        assert rows[1].target == "technical" and rows[1].label == 0
        assert rows[2].snapshot["inputs"] == "v2"
        assert rows[2].target == rows[3].target == "preference"
        assert "sensitive note" not in str(rows)
        partition(rows)
        assert rows[3].split == "excluded"


def test_submission_date_and_superseded_evidence(tmp_path: Path) -> None:
    from datetime import date

    from job_scout.calibration.passive import collect
    from job_scout.sheets.workbook import EPOCH

    path = tmp_path / "apps.db"
    with storage.database(path, create=True) as db:
        with patch("job_scout.storage.now", return_value="2025-01-02T12:00:00+00:00"):
            scan(db, BASE)
        for day in [1, 2, 5]:
            db.execute(
                "INSERT OR REPLACE INTO historical_apps VALUES('book',5,?,?, 'Rejected',1,'verified')",
                (str(day), (date(2025, 1, day) - EPOCH).days),
            )
            lifecycle.capture_submissions(db)
            row = collect(db)[-1]
            if day < 5:
                assert (
                    row.exclusion == "no pre-submission evaluation" and not row.snapshot
                )
            else:
                assert (
                    row.target == "preference"
                    and row.label == 1
                    and row.snapshot["inputs"] == "v1"
                )
        db.execute("UPDATE historical_apps SET status='hold',job=NULL")
    with storage.database(path) as db:
        rows = collect(db)
        assert len(rows) == 3 and all(
            e.exclusion == "superseded or ambiguous match" for e in rows
        )
        assert db.execute("select count(*) from decisions").fetchone()[0] == 0
