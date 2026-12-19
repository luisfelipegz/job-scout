"""Experimental evidence tests use only fictional levels and temporary databases."""

from pathlib import Path

import pytest

from job_scout import storage, views
from job_scout.calibration.evidence import load_evidence
from job_scout.calibration.specialist import shadow
from job_scout.daily import Settings
from job_scout.models import JobPosting
from job_scout.preferences import Search
from job_scout.priority import Policy
from job_scout.profile import load_profile
from job_scout.skills import cleanup, inventory

PAIRS = [
    ("c", "c++"),
    ("cuda", "gpu computing"),
    ("simulation", "molecular dynamics"),
    ("synthetic data generation", "synthetic data generator"),
]
TERMS = [
    "c++",
    "tensorflow",
    "keras",
    "statistics",
    "numerical simulations",
    "scikit-learn",
    "sql",
]


@pytest.fixture
def snapshot(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(tmp_path)
    with storage.database(create=True):
        pass
    names = (
        {n for pair in PAIRS for n in pair}
        | {inventory.canonical(n) for n in TERMS}
        | {"pytorch", "transformers", "transformer models", "python"}
    )
    names.update(f"fixture {i}" for i in range(268 - len(names)))
    with inventory.connection(write=True, init=True, granular=True) as db:
        db.executemany(
            "INSERT INTO skill_inventory(id,name,family,custom,inferred) VALUES(?,?,'Tools',0,'advanced')",
            [(n, n) for n in sorted(names)],
        )
        for n in sorted(names):
            inventory.edit(
                db,
                n,
                "none" if n in {a for a, _ in PAIRS} else "basic",
                theory="working",
                confirm=True,
            )
        db.execute(
            "INSERT INTO skill_history(skill,at,source,previous,updated) VALUES('transformers','test',?,'{}','{}')",
            (cleanup.DISPOSITIONS["transformers"],),
        )
    return storage.DATABASE


def test_complete(snapshot: Path) -> None:
    before = snapshot.read_bytes()
    data = load_evidence(snapshot)
    assert len(data.competencies) == 267
    for name, record in data.competencies.items():
        assert data.lookup(name).evidence == record
        for dimension in (record.practical, record.theoretical):
            assert (
                dimension.confirmed
                and dimension.origin
                and dimension.origin.source == "manual"
            )
    assert snapshot.read_bytes() == before


@pytest.mark.parametrize("left,right", PAIRS)
def test_no_transfer(snapshot: Path, left: str, right: str) -> None:
    data = load_evidence(snapshot)
    assert data.competencies[left].practical.level == "none"
    assert data.competencies[left].theoretical.level == "working"
    assert data.competencies[right].practical.level == "basic"
    with inventory.connection(write=True) as db:
        db.execute("DELETE FROM skill_inventory WHERE id=?", (left,))
    assert load_evidence().lookup(left).evidence is None


def test_partial_and_provenance(snapshot: Path) -> None:
    first = load_evidence().competencies["sql"]
    with inventory.connection(write=True) as db:
        inventory.edit(db, "sql", theory="none", confirm=True)
        inventory.edit(db, "sql", notes="a note")
        db.execute("UPDATE skill_inventory SET confirmed=0 WHERE id='python'")
    data = load_evidence()
    sql = data.competencies["sql"]
    assert sql.practical == first.practical
    assert (
        sql.theoretical.level == "none"
        and sql.theoretical.origin != first.theoretical.origin
    )
    python = data.competencies["python"]
    assert python.practical.level == "unknown" and not python.practical.confirmed
    assert python.practical.origin is None and python.theoretical.confirmed
    assert data.lookup("absent").status == "missing"


def test_terms(snapshot: Path) -> None:
    data = load_evidence()
    for alias, expected in [("torch", "pytorch"), ("C plus plus", "c++")]:
        result = data.lookup(alias)
        assert result.status == "alias" and result.suggested_id == expected
        assert result.evidence is None
    assert data.lookup("transformers").status == "archived"
    assert data.lookup("transformer models").status == "exact"
    assert data.lookup("simulation and modeling").status == "ambiguous"
    with inventory.connection(write=True) as db:
        db.execute("UPDATE skill_inventory SET name='torch' WHERE id='python'")
    collision = load_evidence().lookup("torch")
    assert collision.status == "ambiguous" and collision.evidence is None


def test_profile_conflicts_and_isolation(snapshot: Path) -> None:
    path = Path("fixture.toml")
    path.write_text("[skills]\n" + "".join(f'"{n}" = "advanced"\n' for n in TERMS))
    profile = load_profile(path)
    settings = Settings(profile, Search(), Policy(), "demo")
    jobs = [
        JobPosting(
            "greenhouse",
            "demo",
            str(i),
            "Demo",
            "Research Engineer",
            f"https://example.org/{i}",
            description=body,
        )
        for i, body in enumerate(
            ["Required: SQL and statistics.", "Required: protein design and C++."]
        )
    ]

    def outputs() -> tuple[object, ...]:
        rows = [settings.assess(job) for job in jobs]
        return (
            rows,
            [shadow(r.job.description or "", profile, r.fit.score) for r in rows],
            [
                views.select(rows, v, settings.policy)
                for v in ("technical", "application", "priority", "review")
            ],
        )

    before = outputs()
    data = load_evidence(snapshot)
    assert len(profile.skills) == 7
    for term, level in profile.skills.items():
        # Explicit crosswalk for this comparison only.
        skill = "numerical simulation" if term == "numerical simulations" else term
        record = data.lookup(skill).evidence
        assert record and record.practical.confirmed
        assert record.practical.level == "basic" and level == "advanced"
    assert data.lookup("numerical simulations").evidence is None
    assert load_profile(path) == profile
    assert outputs() == before
