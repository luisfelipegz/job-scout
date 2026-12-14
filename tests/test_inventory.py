"""Private skill inventory isolation with entirely fictional inputs."""

import json
import sqlite3
from pathlib import Path
from unittest.mock import patch

import pytest

from job_scout import storage
from job_scout.__main__ import main
from job_scout.models import JobPosting
from job_scout.profile import Profile, load_profile
from job_scout.skills import inventory as inv
from job_scout.skills.extract import FAMILY, INDEX, extract
from job_scout.skills.market import Posting, Snapshot
from job_scout.skills.review import comparison, entries, priority, report


def market() -> Snapshot:
    job = JobPosting(
        "lever", "board", "foo", "Example", "Researcher", "https://example.org"
    )
    return Snapshot(
        "run 1",
        1,
        [
            Posting(
                1,
                "Example",
                job,
                {"lever"},
                {"research", "ml"},
                True,
                True,
                "usable",
                extract("Required: expert Python. Preferred: PyTorch."),
            )
        ],
    )


@pytest.fixture
def profile(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Profile:
    monkeypatch.chdir(tmp_path)
    with storage.database(create=True) as db:
        db.execute("insert into runs(started,mode) values('2026-01-01','daily')")
    p = Path("private/profile.toml")
    p.write_text(
        '[skills]\npython="advanced"\n[background]\nresearch=["molecular dynamics"]'
    )
    return load_profile(p)


def initialize(profile: Profile) -> None:
    with inv.connection(init=True, write=True) as db:
        inv.refresh(
            db,
            profile,
            {
                "a": "Developed Python and SQL tools. Skills: torch.",
                "b": "Skills: Python.",
            },
            [],
            market(),
        )


def test_candidates(profile: Profile) -> None:
    data = inv.candidates(
        profile,
        {
            "research": "Built SQL tools. Python, TensorFlow. PhD in optics. Developed Spectral widgets.",
            "other": "SQL.",
        },
        ["Spectral widgets", "Not Known"],
    )
    assert data["sql"].inferred == "working"
    assert data["sql"].evidence["other"]["status"] == "partial"
    assert data["tensorflow"].inferred == "unknown"
    assert data["python"].inferred == "advanced"
    assert data["optics"].inferred == "unknown"
    assert data["spectral widgets"].family == "Candidate"
    assert "not known" not in data
    assert data["molecular dynamics"].inferred == "unknown"


def test_rollback(profile: Profile) -> None:
    with pytest.raises(RuntimeError), inv.connection(write=True, init=True):
        raise RuntimeError
    with sqlite3.connect(storage.DATABASE) as db:
        assert not db.execute(
            "select 1 from sqlite_master where name='skill_meta'"
        ).fetchone()


def test_read_only_and_backup(profile: Profile) -> None:
    initialize(profile)
    (backup,) = Path("private").glob("before-*")
    with sqlite3.connect(backup) as old, inv.connection() as db:
        inv.check(old)
        assert old.execute("select * from runs").fetchall() == [
            tuple(x) for x in db.execute("select * from runs")
        ]
        with pytest.raises(sqlite3.OperationalError):
            db.execute("DELETE FROM runs")
        assert len(entries(db)) == len(FAMILY)
        assert not any(r["gap"] == "confirmed gap" for r in entries(db))
        assert "unknown proficiency" in report(db)
    before = storage.DATABASE.read_bytes()
    assert main(["skills", "profile", "--unconfirmed", "--category", "ml"]) == 0
    assert storage.DATABASE.read_bytes() == before


def test_persistence_and_precedence(profile: Profile) -> None:
    initialize(profile)
    with inv.connection(write=True) as db:
        inv.edit(db, "SQL", "basic", "advanced", "first", True)
        inv.edit(db, "python", "unknown", confirm=True)
        inv.edit(db, "torch", "working")
        inv.edit(db, "Docker", "none", confirm=True)
    with storage.database() as db:
        assert db.execute("select count(*) from runs").fetchone()[0] == 1
    with inv.connection(write=True) as db:
        inv.refresh(
            db,
            profile,
            {"b": "Built Python and PyTorch tools. Developed Docker containers."},
            [],
            market(),
        )
        n = db.execute("select count(*) from skill_history").fetchone()[0]
        inv.refresh(
            db,
            profile,
            {"b": "Built Python and PyTorch tools. Developed Docker containers."},
            [],
            market(),
        )
        assert db.execute("select count(*) from skill_history").fetchone()[0] == n
    with inv.connection() as db:
        rows = {r["id"]: r for r in entries(db)}
        assert rows["sql"]["level"] == "basic" and rows["sql"]["target"] == "advanced"
        assert rows["sql"]["notes"] == "first" and rows["sql"]["confirmed"]
        assert rows["python"]["level"] == "unknown"
        assert rows["docker"]["level"] == "none"
        assert (
            rows["pytorch"]["level"] == "working" and not rows["pytorch"]["confirmed"]
        )
        with pytest.raises(ValueError, match="confirm"):
            inv.edit(db, "sql", "none")
        assert (
            db.execute(
                "select count(*) from skill_history where skill='sql'"
            ).fetchone()[0]
            == 3
        )


def test_comparison_and_queue(profile: Profile) -> None:
    initialize(profile)
    with inv.connection(write=True) as db:
        rows = {r["id"]: r for r in entries(db)}
        p = rows["python"]
        assert p["gap"] == "potentially below"
        assert (
            p["counts"]["required"] == 1 and rows["pytorch"]["counts"]["preferred"] == 1
        )
        assert p["breadth"] == 2
        assert priority(rows["pytorch"]) < priority(rows["java"])
        assert (
            comparison("expert", True, "strong", p["counts"])
            == "sufficient for stated levels"
        )
        assert (
            comparison("basic", True, "strong", rows["pytorch"]["counts"]) == "unknown"
        )
        inv.edit(db, "Python", confirm=True)
        inv.edit(db, "pytorch", "none", confirm=True)
        rows = {r["id"]: r for r in entries(db)}
        assert rows["python"]["presentation"] == ["b"]
        assert rows["pytorch"]["gap"] == "confirmed gap"
        assert comparison("working", True, "absent", p["counts"]) == "presentation"


def test_editing(profile: Profile, capsys: pytest.CaptureFixture[str]) -> None:
    initialize(profile)
    with patch("builtins.input", side_effect=["advanced", "expert", "portfolio"]):
        assert (
            main(["skills", "review", "--edit", "--search", "torch", "--top", "1"]) == 0
        )
    assert (
        main(
            [
                "skills",
                "add",
                "Sample Method",
                "--family",
                "Research",
                "--current",
                "basic",
                "--confirm",
            ]
        )
        == 0
    )
    capsys.readouterr()
    assert (
        main(["skills", "profile", "--confirmed", "--search", "torch", "--json"]) == 0
    )
    (r,) = json.loads(capsys.readouterr().out)
    assert (
        r["id"] == "pytorch" and r["notes"] == "portfolio" and r["target"] == "expert"
    )
    with inv.connection(write=True) as db:
        for name in ("sample-method", "SampleMethod", "torch", "scikit learn"):
            with pytest.raises(ValueError, match="already"):
                inv.add(db, name, "other")
        inv.refresh(db, profile, {}, [], market())
        assert inv.row(db, "sample method")["current_level"] == "basic"


def test_taxonomy_collision(profile: Profile, monkeypatch: pytest.MonkeyPatch) -> None:
    initialize(profile)
    with inv.connection(write=True) as db:
        inv.add(db, "Widget", "Tools")
        inv.edit(db, "widget", "working", confirm=True)
        monkeypatch.setitem(INDEX, "widget", "python")
        with pytest.raises(ValueError, match="collision"):
            inv.refresh(db, profile, {}, [], market())
        with pytest.raises(ValueError, match="automatically"):
            inv.reconcile(db, "widget")
        monkeypatch.setitem(INDEX, "widget", "widget")
        monkeypatch.setitem(FAMILY, "widget", "Tools")
        inv.reconcile(db, "widget")
        assert (
            inv.row(db, "widget")["confirmed"] and not inv.row(db, "widget")["custom"]
        )
