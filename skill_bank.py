"""Read the existing private inventory without loading Legacy's migration path."""

import hashlib
import json
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

INVENTORY = Path(__file__).resolve().parent / "private/job-scout.sqlite3"
OVERRIDES = Path("web/skill-overrides.sqlite3")
# Same stored values as job_scout.skills.inventory.LEVELS, without Legacy dependencies.
LEVELS = ("unknown", "none", "basic", "working", "advanced", "expert")


# Presentation spellings only. Never use these labels as inventory keys.
_SPELLINGS = {
    word.casefold(): word
    for word in [
        "A/B",
        "AI",
        "ASIC",
        "AWS",
        "C",
        "C#",
        "C++",
        "CI/CD",
        "COMSOL",
        "CSS",
        "CUDA",
        "Databricks",
        "dbt",
        "ETL",
        "FPGA",
        "GaN",
        "GARCH",
        "GBM",
        "Geant4",
        "Git",
        "GitHub",
        "GPU",
        "GROMACS",
        "gRPC",
        "HTML",
        "JavaScript",
        "JAX",
        "LabVIEW",
        "LAMMPS",
        "LaTeX",
        "LightGBM",
        "LLM",
        "LLMs",
        "MATLAB",
        "Matplotlib",
        "MEMS",
        "MLflow",
        "MongoDB",
        "MPI",
        "MySQL",
        "NLP",
        "Node.js",
        "NumPy",
        "OpenMP",
        "pandas",
        "PCB",
        "PostgreSQL",
        "pyhf",
        "PyTorch",
        "scikit-learn",
        "SciPy",
        "SOLIDWORKS",
        "SQL",
        "SymbolFit",
        "SystemVerilog",
        "TCAD",
        "TensorFlow",
        "TypeScript",
        "UNIX",
        "VHDL",
        "WebGL",
        "XGBoost",
    ]
}
_PHRASES = {
    "power bi": "Power BI",
    "real-time systems": "Real-Time Systems",
    "self-supervised learning": "Self-Supervised Learning",
    "high performance computing": "High-Performance Computing",
    "low latency trading": "Low-Latency Trading",
    "mixed integer programming": "Mixed-Integer Programming",
}


def display_name(name: str) -> str:
    if name.casefold() in _PHRASES:
        return _PHRASES[name.casefold()]
    return " ".join(
        _SPELLINGS.get(word.casefold(), word[:1].upper() + word[1:])
        for word in name.split()
    )


@dataclass(frozen=True)
class Skill:
    identity: str
    name: str
    category: str
    practical_value: str
    theoretical_value: str
    evidence: tuple[str, ...]
    confirmed: bool
    theory_confirmed: bool

    @property
    def label(self) -> str:
        return display_name(self.name)

    @property
    def practical(self) -> str:
        return _level(self.practical_value, self.confirmed)

    @property
    def theoretical(self) -> str:
        return _level(self.theoretical_value, self.theory_confirmed)


def _level(value: str | None, confirmed: int) -> str:
    if not value or value == "unknown":
        return "Unknown"
    return value.capitalize() + ("" if confirmed else " (unconfirmed)")


def project_evidence(root: Path) -> dict[str, list[str]]:
    """Use only a single published support-1 snapshot, never draft mappings."""
    files = list(root.glob("support-1/*/results.json"))
    if not files:
        return {}
    if len(files) != 1:
        raise ValueError("Ambiguous evidence snapshot")
    source = files[0]
    data = json.loads(source.read_text())
    report = source.with_name("review.md").read_text()
    digest = hashlib.sha256(
        (json.dumps(data, sort_keys=True) + report).encode()
    ).hexdigest()
    if data["version"] != "support-1" or digest[:16] != source.parent.name:
        raise ValueError("Unverified evidence snapshot")
    decisions = {
        (d["record_id"], d["skill"]): d for batch in data["reviews"] for d in batch
    }
    evidence: dict[str, list[str]] = {}
    for (record, skill), decision in decisions.items():
        kind = decision["outcome"]
        if kind in ("direct", "transferable", "restricted"):
            evidence.setdefault(skill, []).append(
                f"{record} (reviewed, {kind}) — {decision['contribution']} {decision['limitation'] or ''}".strip()
            )
    for finding in data["results"]:
        link = finding["reference"]["link"]
        if (
            finding["status"] == "supported"
            and (link["record_id"], link["skill"]) not in decisions
        ):
            evidence.setdefault(link["skill"], []).append(
                f"{link['record_id']} (automatically linked, {finding['kind']}) — {link['quote']}"
            )
    return evidence


def load_skills(path: Path = INVENTORY) -> list[Skill]:
    """Project stored ratings and excerpts, excluding Legacy archive dispositions."""
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        rows = db.execute("""
            SELECT id,name,family,current_level,confirmed,theory,theory_confirmed,evidence,notes
            FROM skill_inventory AS s WHERE NOT EXISTS (
                SELECT 1 FROM skill_history AS h WHERE h.skill=s.id
                AND (h.source LIKE 'archive: %' OR h.source LIKE 'superseded: %')
            ) ORDER BY id
        """).fetchall()
    try:
        projects = project_evidence(path.parent / "qualification")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ValueError("Project evidence could not be verified.") from exc
    overrides = path.parent / OVERRIDES
    edits: dict[str, tuple[str | None, str | None]] = {}
    state: dict[str, tuple[str | None, int]] = {}
    if overrides.is_file() and overrides.stat().st_size:
        with closing(sqlite3.connect(overrides.as_uri() + "?mode=ro", uri=True)) as db:
            if db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='skill_state'"
            ).fetchone():
                state = {
                    key: (name, removed)
                    for key, name, removed in db.execute(
                        "SELECT id,name,removed FROM skill_state"
                    )
                }
            edits = {
                key: (p, t)
                for key, p, t in db.execute(
                    "SELECT id, practical, theoretical FROM overrides"
                )
            }
    skills = []
    for row in rows:
        evidence = [
            f"{Path(source).name} ({item['status']}) — {item['excerpt']}"
            for source, item in json.loads(row["evidence"] or "{}").items()
            if item.get("excerpt")
        ]
        if row["notes"]:
            evidence.append(f"Notes — {row['notes']}")
        evidence.extend(projects.get(row["id"], []))
        practical, theoretical = edits.get(row["id"], (None, None))
        skills.append(
            Skill(
                row["id"],
                row["name"],
                row["family"] or "Category unknown",
                practical or row["current_level"] or "unknown",
                theoretical or row["theory"] or "unknown",
                tuple(evidence),
                bool(practical or row["confirmed"]),
                bool(theoretical or row["theory_confirmed"]),
            )
        )
    for key, (name, removed) in state.items():
        if name and not removed:
            p, t = edits[key]
            skills.append(
                Skill(key, name, "", p or "unknown", t or "unknown", (), True, True)
            )
    return [skill for skill in skills if not state.get(skill.identity, (None, 0))[1]]


def search_skills(skills: list[Skill], query: str) -> list[Skill]:
    term = query.strip().casefold()
    return sorted(
        (s for s in skills if term in s.name.casefold() or term in s.label.casefold()),
        key=lambda s: (s.label.casefold(), s.identity),
    )


def save_levels(
    skill: Skill, practical: str, theoretical: str, *, path: Path = INVENTORY
) -> None:
    """Only changed dimensions override the read-only inventory."""
    if practical not in LEVELS or theoretical not in LEVELS:
        raise ValueError("Choose a listed proficiency level.")
    if (practical, theoretical) == (skill.practical_value, skill.theoretical_value):
        return
    with _write(path) as db:
        if db.execute(
            "SELECT 1 FROM skill_state WHERE id=? AND removed=1", (skill.identity,)
        ).fetchone():
            raise ValueError("This skill has been removed.")
        db.execute(
            """INSERT INTO overrides(id, practical, theoretical) VALUES(?,?,?)
            ON CONFLICT(id) DO UPDATE SET
            practical=COALESCE(excluded.practical, overrides.practical),
            theoretical=COALESCE(excluded.theoretical, overrides.theoretical)""",
            (
                skill.identity,
                practical if practical != skill.practical_value else None,
                theoretical if theoretical != skill.theoretical_value else None,
            ),
        )


@contextmanager
def _write(path: Path) -> Iterator[sqlite3.Connection]:
    """Only the private Web sidecar is writable. Existing overrides remain valid."""
    target = path.parent / OVERRIDES
    target.parent.mkdir(mode=0o700, exist_ok=True)
    target.touch(mode=0o600, exist_ok=True)
    with closing(sqlite3.connect(target)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS overrides (
            id TEXT PRIMARY KEY, practical TEXT, theoretical TEXT)""")
        db.execute("""CREATE TABLE IF NOT EXISTS skill_state (
            id TEXT PRIMARY KEY, name TEXT, removed INTEGER NOT NULL DEFAULT 0)""")
        yield db


def _names(name: str) -> set[str]:
    clean = " ".join(name.split())
    return {clean.casefold(), display_name(clean).casefold()}


def add_skill(
    name: str, practical: str, theoretical: str, *, path: Path = INVENTORY
) -> str:
    name = " ".join(name.split())
    if not name:
        raise ValueError("Enter a skill name.")
    if practical not in LEVELS or theoretical not in LEVELS:
        raise ValueError("Choose both proficiency levels.")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as legacy:
        existing = dict(legacy.execute("SELECT id,name FROM skill_inventory"))
    with _write(path) as db:
        existing.update(
            db.execute("SELECT id,name FROM skill_state WHERE name IS NOT NULL")
        )
        names = _names(name)
        if any(
            names & (_names(label) | {key.casefold()})
            for key, label in existing.items()
        ):
            raise ValueError(
                "This skill already exists in the active or archived inventory."
            )
        key = "web:" + uuid4().hex
        if key in existing:
            raise ValueError("Skill ID collision. Please retry.")
        db.execute("INSERT INTO skill_state(id,name) VALUES (?,?)", (key, name))
        db.execute(
            "INSERT INTO overrides(id,practical,theoretical) VALUES (?,?,?)",
            (key, practical, theoretical),
        )
        return key


def remove_skill(skill: Skill, *, path: Path = INVENTORY) -> None:
    with _write(path) as db:
        db.execute(
            """INSERT INTO skill_state(id,removed) VALUES (?,1)
            ON CONFLICT(id) DO UPDATE SET removed=1""",
            (skill.identity,),
        )
