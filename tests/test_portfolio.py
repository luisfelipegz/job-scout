"""Portfolio regression fixtures use only temporary, fictional postings."""

import json
from dataclasses import asdict
from pathlib import Path

import pytest

from job_scout import accessibility as a
from job_scout import portfolio as p
from job_scout import registry, simulation, storage
from job_scout.__main__ import main
from job_scout.config import Company
from job_scout.models import JobPosting
from job_scout.profile import load_profile
from job_scout.skills import inventory
from job_scout.skills.market import Snapshot

INTRO = "Our team develops and tests new methods for analyzing laboratory observations across a variety of instruments. Colleagues share results in regular discussions and document procedures for future experiments. "
JOBS = [
    (
        "Quantitative Researcher",
        "quantitative",
        "Required: working practical SQL. Preferred: working practical SQL.",
    ),
    (
        "ML Scientist",
        "ml",
        "Required: working practical SQL. Advanced practical Python.",
    ),
    ("Data Scientist", "statistics", "Required: experience with SQL."),
    (
        "Computational Physicist",
        "physics",
        "Required: working practical SQL. Required: basic practical Julia.",
    ),
    (
        "Research Engineer",
        "scientific_software",
        "Preferred: working practical SQL. Required: advanced practical C++ and C plus plus.",
    ),
    ("Researcher", "research", "Required: working practical SQL."),
]


@pytest.fixture
def sample(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    profile = load_profile(Path("examples/profile.example.toml"))
    monkeypatch.chdir(tmp_path)
    with storage.database(create=True) as db:
        db.executescript(registry.SCHEMA)
        db.execute("INSERT INTO runs(started,mode) VALUES('2026-01-01','daily')")
        registry.register(
            db, [Company("Demo", "demo"), Company("Demo", "second", "lever")]
        )
        for i, (title, category, body) in enumerate([*JOBS, JOBS[0]], 1):
            source, board = ("lever", "second") if i == 7 else ("greenhouse", "demo")
            url = f"https://example.org/jobs/{1 if i == 7 else i}"
            job = JobPosting(
                source, board, str(i), "Demo", title, url, description=INTRO + body
            )
            checks = (
                [
                    {
                        "rule": "experience",
                        "reason": "posting minimum: 8 years",
                        "status": "INELIGIBLE",
                    }
                ]
                if i == 4
                else []
            )
            data = {
                "fit": {"version": "fit-v3", "score": 80 if i <= 2 else 50},
                "priority": {"authorization": {"checks": checks}},
            }
            db.execute(
                """INSERT INTO jobs(source,board,external_id,first_seen,last_seen,canonical,content_hash,posting,settings,assessment,queue,misses) VALUES(?,?,?,'','',?,'',?,'',?,'review',?)""",
                (
                    source,
                    board,
                    str(i),
                    url,
                    json.dumps(asdict(job)),
                    json.dumps(data),
                    int(i == 6),
                ),
            )
            db.execute("insert into discovery values(?,?,?)", (i, category, "title"))
    with inventory.connection(write=True, init=True, granular=True) as db:
        inventory.refresh(db, profile, {}, [], Snapshot("test", 0, []))
        for name in ["python", "sql", "c++"]:
            inventory.edit(db, name, "basic", confirm=True)
    return storage.DATABASE


def test_distinct(sample: Path) -> None:
    before = sample.read_bytes()
    with inventory.connection() as db:
        result = p.portfolio(db, p.Filters(), skill="sql")
        assert result == p.portfolio(db, p.Filters(), skill="sql")
        assert result["analyzed"] == result["selected"] == 5
        assert result["excluded"] == {"duplicate": [7], "posting status": [6]}
        assert result["distribution"]["tiers"] == {"strong": 2, "relevant": 3}
        assert result["contexts"][1]["score"] == 80
        outcomes = result["scenarios"][0]["outcomes"]
        explicit = outcomes["explicit"]
        assert explicit["newly_satisfied"] == {"required": 3, "preferred": 2}
        assert explicit["technical_readiness"] == 4 and explicit["blocked"] == 1
        assert explicit["accessible"] == 1
        assert explicit["remaining"]["required"] == 2
        for job in explicit["affected"]:
            direct = simulation.simulate(
                db, job["job_id"], [("sql", "practical", "working")]
            )
            assert job["after"] == direct.evidence_only.hypothetical
        assert outcomes["working"]["assumed_only"] == {"required": 1}
        assert outcomes["advanced"]["assumed_only"] == {}
        assert result["scenarios"][0]["sensitivity"] == "sensitive"
        assert any(r["skill"] == "julia" for r in result["coverage"])
    assert sample.read_bytes() == before


def test_population(sample: Path) -> None:
    with inventory.connection() as db:
        for f, ids in [
            (p.Filters(category="ml"), [2]),
            (p.Filters(employer="other"), []),
            (p.Filters(status="missed"), [6]),
            (p.Filters(tier="strong", employer="demo"), [1, 2]),
            (p.Filters(eligibility="INELIGIBLE"), [4]),
        ]:
            report = p.portfolio(db, f)
            assert list(report["jobs"]) == ids
            assert sum(map(len, report["excluded"].values())) + report["selected"] == 7
        assert (
            p.portfolio(
                db,
                p.Filters(),
                overrides=[("required", "practical", "working")],
                skill="sql",
            )["scenarios"][0]["sensitivity"]
            == "consistent"
        )


def test_limits() -> None:
    known = {
        "sql": a.Rating("basic", "none"),
        "python": a.Rating(),
        "transformers": a.Rating("basic"),
    }
    assert [
        (c.skill, c.dimension, c.hypothetical) for c in p.changes(known, cap="basic")
    ] == [("sql", "theoretical", "basic")]
    assert len(p.changes(known, to="expert")) == 2
    with pytest.raises(ValueError):
        p.changes(known, skill="python")
    with pytest.raises(ValueError):
        p.changes(known, skill="transformers")


def test_top(sample: Path, capsys: pytest.CaptureFixture[str]) -> None:
    args = ["accessibility", "opportunities", "--json", "--top"]
    assert main([*args, "1"]) == 0
    first = capsys.readouterr().out
    assert main([*args, "10"]) == 0
    assert first == capsys.readouterr().out
    assert main(args[:2]) == 0
    assert "selected 5" in capsys.readouterr().out


def test_calibration_cli(sample: Path, capsys: pytest.CaptureFixture[str]) -> None:
    original = sample.read_bytes()
    args = ["skills", "calibration-queue", "--category", "physics"]
    assert main(args) == 0
    first = capsys.readouterr().out
    assert "julia | unknown | unknown" in first
    assert main(args) == 0
    assert first == capsys.readouterr().out
    assert sample.read_bytes() == original


def test_experimental_snapshot_isolation(sample: Path) -> None:
    from job_scout.calibration.evidence import load_evidence
    from job_scout.priority import Policy

    with inventory.connection() as db:
        selection = p.select(db, p.Filters(), Policy())
        baseline = a.analyze(db, 1)
        assert selection[0] and load_evidence(sample).lookup("sql").evidence
        assert p.select(db, p.Filters(), Policy()) == selection
        assert a.analyze(db, 1) == baseline
