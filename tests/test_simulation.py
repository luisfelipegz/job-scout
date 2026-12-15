"""Offline VI-C.2 scenarios using an actual temporary inventory."""

import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from job_scout import accessibility, storage
from job_scout.__main__ import main
from job_scout.calibration.specialist import shadow
from job_scout.daily import Settings
from job_scout.models import JobPosting
from job_scout.preferences import Search
from job_scout.priority import Policy
from job_scout.profile import load_profile
from job_scout.simulation import simulate
from job_scout.skills import cleanup, inventory
from job_scout.skills.market import Snapshot

INTRO = "Our research group designs new experiments and works with colleagues to interpret the results. We share our findings with the scientific community and maintain equipment for the entire department. "
SQL = ("sql", "practical", "working")
PYTHON = ("python", "practical", "advanced")


@pytest.fixture
def db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[sqlite3.Connection]:
    profile = load_profile(Path("examples/profile.example.toml"))
    monkeypatch.chdir(tmp_path)
    settings = Settings(profile, Search(), Policy(), "test")
    bodies = [
        "Required: advanced practical experience with Python. Preferred: working practical SQL.",
        "Required: experience with SQL. Advanced practical Python.",
        "Required: basic practical Docker. Expert practical Linux.",
        "Required: practical experience with transformers. Experience with distributed/cloud computing.",
        "Required: working practical SQL. Advanced theoretical knowledge of SQL.",
        "Required: advanced practical experience with Python. Minimum 8 years of professional experience.",
    ]
    jobs = [
        JobPosting(
            "lever",
            "board",
            str(i),
            "Example",
            "Research Engineer",
            "https://example.org/" + str(i),
            description=INTRO + t,
        )
        for i, t in enumerate(bodies)
    ]

    def scores() -> list[tuple[object, ...]]:
        return [
            (o, shadow(job.description or "", profile, o.fit.score))
            for job in jobs
            for o in [settings.assess(job)]
        ]

    baseline = scores()
    with storage.database(create=True) as conn:
        conn.execute("insert into runs(started,mode) values('2026-01-01','daily')")
        for job in jobs:
            storage.record(conn, 1, job, None, settings.assess(job), "test", "digest")
        conn.execute(
            "UPDATE jobs SET assessment=? WHERE id=6",
            (
                json.dumps(
                    {
                        "decision": {
                            "eligibility": {
                                "checks": [
                                    {
                                        "rule": "experience",
                                        "status": "INELIGIBLE",
                                        "reason": "posting minimum: 8 years",
                                    }
                                ]
                            }
                        }
                    }
                ),
            ),
        )
    with inventory.connection(write=True, init=True, granular=True) as conn:
        inventory.refresh(conn, profile, {}, [], Snapshot("test", 0, []))
        inventory.edit(conn, "python", "working", confirm=True)
        inventory.edit(conn, "sql", "basic", theory="basic", confirm=True)
        inventory.edit(conn, "docker", "none", confirm=True)
        inventory.add(conn, "transformers", "Legacy")
        conn.execute(
            "INSERT INTO skill_history(skill,at,source,previous,updated) VALUES('transformers','test',?,'{}','{}')",
            (cleanup.DISPOSITIONS["transformers"],),
        )
    snapshot = storage.DATABASE.read_bytes()
    with inventory.connection() as conn:
        assert conn.execute("pragma query_only").fetchone()[0]
        yield conn
    assert storage.DATABASE.read_bytes() == snapshot
    assert scores() == baseline


def test_fixed_evidence(db: sqlite3.Connection) -> None:
    baseline = accessibility.analyze(db, 1)
    result = simulate(db, 1, [PYTHON, SQL])
    assert result == simulate(db, 1, [PYTHON, SQL])
    assert result.exploratory is None
    diff = result.evidence_only
    assert diff.baseline == baseline.findings == ["Skill gaps identified"]
    assert diff.hypothetical == ["Accessible on assessed requirements"]
    assert diff.classification_changed
    assert diff.newly_satisfied == {"required": 1, "preferred": 1, "unspecified": 0}
    assert [t.requirement for t in diff.transitions] == baseline.requirements
    assert all(t.threshold_source == "explicit" for t in diff.transitions)
    assert accessibility.analyze(db, 1) == baseline


def test_independent(db: sqlite3.Connection) -> None:
    preferred = simulate(db, 1, [SQL]).evidence_only
    assert (
        preferred.newly_satisfied["preferred"] == 1
        and preferred.newly_satisfied["required"] == 0
    )
    assert not preferred.classification_changed
    theoretical = ("sql", "theoretical", "working")
    below = simulate(db, 5, [theoretical]).evidence_only
    assert len(below.remaining_required_gaps) == 2
    both = simulate(db, 5, [SQL, ("sql", "theoretical", "advanced")]).evidence_only
    assert both.newly_satisfied["required"] == 2


def test_unknown_and_none(db: sqlite3.Connection) -> None:
    s = simulate(
        db, 3, [("docker", "practical", "basic"), ("linux", "practical", "expert")]
    )
    assert s.changes[0].original == "none" and s.changes[0].improvement
    assert s.changes[1].original == "unknown" and s.changes[1].improvement is None
    assert s.evidence_only.newly_satisfied["required"] == 1


def test_ambiguous(db: sqlite3.Connection) -> None:
    result = simulate(
        db,
        4,
        [
            ("transformer models", "practical", "expert"),
            ("distributed computing", "practical", "expert"),
        ],
        [("required", "practical", "basic")],
    )
    assert result.exploratory
    assert len(result.exploratory.remaining_unassessed) == 2
    assert all(t.after == "unresolved" for t in result.exploratory.transitions)


def test_assumptions(db: sqlite3.Connection) -> None:
    plain = simulate(db, 2, [SQL])
    for threshold, expected in [("basic", 0), ("working", 1), ("advanced", 0)]:
        s = simulate(db, 2, [SQL], [("required", "practical", threshold)])
        assert s.evidence_only == plain.evidence_only
        assert s.exploratory and s.exploratory.mode == "exploratory"
        sql, python = s.exploratory.transitions
        assert sql.threshold_source == "assumed" and sql.requirement.threshold is None
        assert (
            python.threshold_source == "explicit"
            and python.effective_threshold == "advanced"
        )
        assert s.exploratory.newly_satisfied["required"] == expected


def test_barrier(db: sqlite3.Connection) -> None:
    s = simulate(db, 6, [PYTHON])
    assert s.constraints == accessibility.analyze(db, 6).constraints
    assert "Non-skill barriers identified" in s.evidence_only.hypothetical
    assert not s.evidence_only.remaining_required_gaps


def test_invalid(db: sqlite3.Connection) -> None:
    for changes in [
        [],
        [SQL, SQL],
        [("transformers", "practical", "expert")],
        [("ghost", "practical", "basic")],
        [("sql", "practical", "none")],
        [("sql", "both", "basic")],
        [("sql", "practical", "unknown")],
    ]:
        with pytest.raises(ValueError):
            simulate(db, 1, changes)
    with pytest.raises(ValueError):
        simulate(db, 1, [SQL], [("required", "practical", "none")])


def test_cli(db: sqlite3.Connection, capsys: pytest.CaptureFixture[str]) -> None:
    args = [
        "accessibility",
        "simulate",
        "--job-id",
        "2",
        "--change",
        *SQL,
        "--change",
        *PYTHON,
        "--assume",
        "required",
        "practical",
        "working",
    ]
    assert main(args) == 0
    text = capsys.readouterr().out
    assert "EVIDENCE-ONLY" in text and "EXPLORATORY" in text
    assert main([*args, "--json"]) == 0
    assert (
        json.loads(capsys.readouterr().out)["exploratory"]["newly_satisfied"][
            "required"
        ]
        == 2
    )
