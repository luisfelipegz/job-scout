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


def test_granular_upgrade_and_history(profile: Profile) -> None:
    initialize(profile)
    with inv.connection(write=True) as db:
        inv.edit(db, "machine learning", "advanced", "expert", "general", True)
        inv.add(db, "Custom technique", "My methods")
        inv.edit(db, "Custom technique", "basic", confirm=True)
        before = [tuple(r) for r in db.execute("select * from skill_history")]
        old = inv.row(db, "machine learning")
    with inv.connection(write=True, granular=True) as db:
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
        assert all(inv.row(db, "machine learning")[k] == v for k, v in old.items())
        assert inv.row(db, "Custom technique".lower())["confirmed"]
        assert inv.row(db, "python")["evidence"]
        assert [
            tuple(r) for r in db.execute("select * from skill_history order by seq")
        ][: len(before)] == before
        assert inv.row(db, "decision trees")["current_level"] is None
        assert inv.row(db, "graph neural networks")["inferred"] == "unknown"
        assert inv.row(db, "random forests")["confirmed"] == 0
        inv.check(db)
    assert len(list(Path("private").glob("before-granular-*"))) == 1


def test_relationships() -> None:
    from job_scout.skills import taxonomy as tax

    tax.validate(tax.EDGES)
    assert {r for _, r, _ in tax.EDGES} == {
        "is_a",
        "uses",
        "related_to",
        "prerequisite_for",
        "applied_in",
    }
    assert "graph neural networks" in tax.descendants(
        "deep learning"
    ) & tax.descendants("neural networks")
    assert "geant4" in tax.domain("simulation") and "pytorch" in tax.domain("ml")
    assert tax.kind("tensorflow") == "tool" and tax.kind("decision trees") == "method"
    assert not tax.broad("graph neural networks") and tax.broad("simulation")
    with pytest.raises(ValueError, match="Cyclic"):
        tax.validate(
            [*tax.EDGES, ("machine learning", "is_a", "graph neural networks")]
        )


def test_independent_ratings(profile: Profile) -> None:
    with inv.connection(write=True, init=True, granular=True) as db:
        m = market()
        m.posts[0].evidence = extract(
            "Required: Machine learning and simulation. Preferred: deep learning."
        )
        inv.refresh(db, profile, {}, [], m)
        inv.edit(db, "graph neural networks", "advanced", confirm=True)
        inv.edit(
            db,
            "monte carlo option pricing",
            "working",
            confirm=True,
            theory="advanced",
            theory_target="expert",
        )
        inv.edit(db, "pytorch", theory="advanced", confirm=True)
        assert not inv.row(db, "pytorch")["confirmed"]
        assert inv.row(db, "geant4")["current_level"] is None
        inv.edit(db, "geant4", "advanced", confirm=True)
        inv.refresh(db, profile, {}, [], m)
        r = {v["id"]: v for v in entries(db)}
        for k in (
            "decision trees",
            "deep learning",
            "machine learning",
            "pytorch",
            "computational fluid dynamics",
            "simulation",
            "monte carlo",
            "random forests",
        ):
            assert r[k]["level"] == "unknown"
        assert r["machine learning"]["exposure"] == ["graph neural networks"]
        assert r["deep learning"]["gap"] == "domain exposure only"
        assert r["simulation"]["gap"] == "domain exposure only"
        assert r["pytorch"]["theory_confirmed"]
        assert r["monte carlo option pricing"]["theory_target"] == "expert"
        assert r["monte carlo option pricing"]["level"] == "working"
        assert "monte carlo option pricing" in report(db, True)
        assert report(db, True) == report(db, True)
        with pytest.raises(ValueError, match="confirm"):
            inv.edit(db, "pytorch", theory="basic")


def test_extra_evidence(profile: Profile) -> None:
    from dataclasses import replace

    from job_scout.skills import taxonomy as tax

    body = "Required: GEANT4. Preferred: random forests. Experience with Monte Carlo option pricing."
    original = extract(body)
    assert "geant4" not in original
    assert tax.extra(body)["geant4"].kind == "required"
    assert tax.extra(body)["random forests"].kind == "preferred"
    assert set(tax.extra("Required: particle transport.")) == {"particle transport"}
    m = market()
    m.posts[0].job = replace(m.posts[0].job, description=body)
    m.posts[0].evidence = original.copy()
    with inv.connection(write=True, init=True, granular=True) as db:
        inv.refresh(
            db, profile, {"cv": "Implemented Monte Carlo option pricing."}, [], m
        )
        r = {v["id"]: v for v in entries(db)}
        assert r["monte carlo"]["level"] == "unknown"
        assert r["geant4"]["examples"][0]["term"] == "GEANT4"
        assert r["geant4"]["counts"]["required"] == 1
        assert r["monte carlo option pricing"]["cv"] == "partial"
        assert m.posts[0].evidence == original == extract(body)
        assert "geant4" not in FAMILY


def test_granular_cli(profile: Profile, capsys: pytest.CaptureFixture[str]) -> None:
    with inv.connection(write=True, init=True, granular=True) as db:
        inv.refresh(db, profile, {}, [], market())
    assert main(["skills", "taxonomy", "--domain", "simulation"]) == 0
    assert "geant4" in capsys.readouterr().out
    with patch("builtins.input", side_effect=["advanced", "expert", "theory only"]):
        assert (
            main(["skills", "review", "--edit", "--search", "geant4", "--theory"]) == 0
        )
    assert (
        main(
            [
                "skills",
                "edit",
                "monte carlo option pricing",
                "--current",
                "working",
                "--theory",
                "advanced",
                "--confirm",
            ]
        )
        == 0
    )
    capsys.readouterr()
    assert (
        main(["skills", "profile", "--granular", "--search", "geant4", "--json"]) == 0
    )
    (r,) = json.loads(capsys.readouterr().out)
    assert r["level"] == "unknown" and r["theory"] == "advanced"
    assert main(["skills", "review", "--json"]) == 0
    assert all(not r["general"] for r in json.loads(capsys.readouterr().out))


def test_granular_rollback_and_custom_hold(profile: Profile) -> None:
    initialize(profile)
    with inv.connection(write=True) as db:
        inv.add(db, "Transformers", "Private")
        inv.edit(db, "transformers", "advanced", confirm=True)
    with pytest.raises(RuntimeError), inv.connection(write=True, granular=True) as db:
        raise RuntimeError("abort")
    with inv.connection() as db:
        assert db.execute("select version from skill_meta").fetchone()[0] == 1
        assert "theory" not in inv.row(db, "transformers")
    with (
        patch("job_scout.storage.now", return_value="2026-01-01T12:00:00+00:00"),
        inv.connection(write=True, granular=True) as db,
    ):
        inv.refresh(db, profile, {}, [], market())
        r = {v["id"]: v for v in entries(db)}
        assert r["transformers"]["unresolved"] and r["transformers"]["confirmed"]
        assert r["transformer models"]["level"] == "unknown"
        inv.edit(db, "monte carlo option pricing", "advanced", confirm=True)
        inv.edit(db, "geant4", theory="expert", confirm=True)
        assert inv.row(db, "geant4")["current_level"] is None
        with pytest.raises(ValueError, match="confirmed theory"):
            inv.edit(db, "geant4", theory="working")


def test_calibration_cleanup(
    profile: Profile, capsys: pytest.CaptureFixture[str]
) -> None:
    from dataclasses import replace

    from job_scout.skills import cleanup

    body = "Required: feature engineering, cloud computing. Preferred: transformer models and transformers. Feature engineering is required."
    m = market()
    post = m.posts[0]
    post.job = replace(post.job, description=body)
    post.evidence = extract(body)
    profile = replace(profile, experience=("transformers",))
    cvs = {"sample": "Built distributed/cloud computing pipelines."}
    with inv.connection(write=True, init=True, granular=True) as db:
        inv.refresh(db, profile, cvs, [cleanup.COMPOSITE], m)
        inv.add(db, "Feature Engineering", "EXACT_FAMILY_NAME")
        inv.add(db, "Cloud Computing", "Infrastructure")
        for name, v in [
            (cleanup.FEATURE, "working"),
            (cleanup.CLOUD, "none"),
            ("distributed computing", "basic"),
            (cleanup.MODELS, "working"),
        ]:
            inv.edit(db, name, v, "advanced", "keep me", True, theory=v)
        for name in cleanup.DISPOSITIONS:
            db.execute(
                "UPDATE skill_overlay SET ambiguous=1,legacy=1 WHERE skill=?", (name,)
            )
            db.execute(
                "INSERT OR IGNORE INTO skill_overlay(skill,version,legacy,ambiguous) VALUES(?,'granular-1',1,1)",
                (name,),
            )
        original = {
            r["id"]: dict(r) for r in db.execute("select * from skill_inventory")
        }
        assert original[cleanup.COMPOSITE]["inferred"] == "working"
        history = list(db.execute("select * from skill_history order by seq"))
        cleanup.repair(db, m)
        assert cleanup.TRANSFORMERS not in cleanup.archived(db)
        cleanup.repair(db, m, verified_ml=True)
        n = db.total_changes
        cleanup.repair(db, m, verified_ml=True)
        assert db.total_changes == n
        assert (
            list(db.execute("select * from skill_history order by seq"))[: len(history)]
            == history
        )
        assert (
            inv.row(db, cleanup.FEATURE)["family"]
            == FAMILY[cleanup.MODELS]
            == "ML methods"
        )
        assert (
            db.execute(
                "select count(*) from skill_inventory where family='EXACT_FAMILY_NAME'"
            ).fetchone()[0]
            == 0
        )
        for name, r in original.items():
            updated = inv.row(db, name)
            assert {k for k in r if r[k] != updated[k]} <= (
                {"family", "demand"}
                if name in (cleanup.FEATURE, cleanup.CLOUD)
                else set()
            )
        for name in cleanup.DISPOSITIONS:
            with pytest.raises(ValueError, match="canonical"):
                inv.edit(db, name, "expert", confirm=True)
        inv.refresh(db, profile, cvs, [], m)
        rows = {r["id"]: r for r in entries(db)}
        assert not set(rows).intersection(cleanup.DISPOSITIONS)
        assert rows[cleanup.CLOUD]["cv"] == "absent"
        assert rows[cleanup.CLOUD]["level"] == rows[cleanup.CLOUD]["theory"] == "none"
        assert (
            rows["distributed computing"]["level"]
            == rows["distributed computing"]["theory"]
            == "basic"
        )
        for name in (cleanup.FEATURE, cleanup.MODELS):
            assert rows[name]["level"] == rows[name]["theory"] == "working"
            assert rows[name]["counts"]["total"] == 1
        assert rows["docker"]["level"] == "unknown"
    assert main(["skills", "profile", "--search", "transformers", "--json"]) == 0
    (result,) = json.loads(capsys.readouterr().out)
    assert result["id"] == cleanup.MODELS


def test_direct_inventory_phrases() -> None:
    from job_scout.skills.cleanup import direct

    assert not direct(
        "Required: distributed/cloud computing. AWS or Azure. Transformers."
    )
    assert direct("Preferred: cloud computing.")["cloud computing"].kind == "preferred"
    assert (
        direct("Required: feature engineering.")["feature engineering"].kind
        == "required"
    )
    assert "transformer models" not in extract("Experience with power transformers.")
