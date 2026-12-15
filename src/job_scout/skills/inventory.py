"""Private inventory. Refresh owns evidence only. People own assessments."""

import json
import re
import sqlite3
from collections import Counter
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from job_scout import storage
from job_scout.profile import LEVEL, Profile

from . import cleanup
from . import taxonomy as tax
from .extract import FAMILY, INDEX, MATCH, VERSION, identify, key
from .market import Snapshot

ROOT = Path("private/vi-b")
LEVELS = ("unknown", "none", *LEVEL)
SCHEMA = """
CREATE TABLE skill_inventory(
 id TEXT PRIMARY KEY, name TEXT NOT NULL, family TEXT NOT NULL,
 custom INTEGER NOT NULL, evidence TEXT NOT NULL DEFAULT '{}',
 demand TEXT NOT NULL DEFAULT '{}', inferred TEXT NOT NULL DEFAULT 'unknown',
 confidence TEXT NOT NULL DEFAULT 'unknown', current_level TEXT, target TEXT,
 confirmed INTEGER NOT NULL DEFAULT 0, reviewed TEXT, notes TEXT NOT NULL DEFAULT '');
CREATE TABLE skill_history(
 seq INTEGER PRIMARY KEY, skill TEXT NOT NULL, at TEXT NOT NULL, source TEXT NOT NULL,
 previous TEXT, updated TEXT NOT NULL);
CREATE TABLE skill_meta(version INTEGER PRIMARY KEY, snapshot TEXT, cvs TEXT, taxonomy TEXT);
INSERT INTO skill_meta VALUES(1,NULL,'[]',NULL);
"""


def check(db: sqlite3.Connection) -> None:
    if (
        db.execute("PRAGMA integrity_check").fetchone()[0] != "ok"
        or db.execute("PRAGMA foreign_key_check").fetchone()
    ):
        raise ValueError("Database integrity check failed")


@contextmanager
def connection(
    path: Path = storage.DATABASE,
    *,
    write: bool = False,
    init: bool = False,
    granular: bool = False,
) -> Iterator[sqlite3.Connection]:
    if path.is_symlink() or path.stat().st_mode & 0o077:
        raise ValueError("Use an owner-only local database")
    mode = "rw" if write else "ro"
    with closing(
        sqlite3.connect(path.resolve().as_uri() + "?mode=" + mode, uri=True)
    ) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        if not write:
            db.execute("PRAGMA query_only=ON")
        exists = db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='skill_meta'"
        ).fetchone()
        version = (
            db.execute("SELECT version FROM skill_meta").fetchone()[0] if exists else 0
        )
        if version not in (0, 1, 2):
            raise ValueError("Unsupported inventory version")
        upgrade = granular and version < 2
        if not exists or upgrade:
            if not write or (not exists and not init):
                raise ValueError("Initialize with skills refresh first")
            if db.execute("PRAGMA user_version").fetchone()[0] != 1:
                raise ValueError("Unsupported production database")
            backup = path.with_name(
                ("before-granular-" if upgrade else "before-inventory-")
                + storage.now().replace(":", "-")
                + ".sqlite3"
            )
            backup.touch(mode=0o600, exist_ok=False)
            with closing(sqlite3.connect(backup)) as dest:
                db.backup(dest)
                check(dest)
        with db:
            if not exists:
                db.executescript("BEGIN IMMEDIATE;" + SCHEMA)
            else:
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            if upgrade:
                for column in (
                    "theory TEXT",
                    "theory_confirmed INTEGER NOT NULL DEFAULT 0",
                    "theory_target TEXT",
                ):
                    db.execute("ALTER TABLE skill_inventory ADD COLUMN " + column)
                db.execute(
                    "CREATE TABLE skill_overlay(skill TEXT PRIMARY KEY, version TEXT NOT NULL, legacy INTEGER NOT NULL, ambiguous INTEGER NOT NULL, examples TEXT NOT NULL DEFAULT '[]')"
                )
                for item in db.execute(
                    "SELECT id,custom FROM skill_inventory"
                ).fetchall():
                    skill = item["id"]
                    ambiguous = skill in tax.UNCLEAR or bool(
                        item["custom"] and key(skill) in tax.ALIASES
                    )
                    db.execute(
                        "INSERT INTO skill_overlay VALUES(?,?,?,?, '[]')",
                        (skill, tax.VERSION, 1, ambiguous),
                    )
                db.execute("UPDATE skill_meta SET version=2")
            yield db
            if not exists or upgrade:
                check(db)


def canonical(term: str) -> str:
    normalized = key(term)
    if normalized in tax.ALIASES:
        return tax.ALIASES[normalized]
    if normalized in INDEX:
        return INDEX[normalized]
    matches = {
        value for name, value in INDEX.items() if compact(name) == compact(normalized)
    }
    if len(matches) == 1:
        return matches.pop()
    return (
        normalized.removesuffix("s")
        if normalized.endswith((" simulations", " generators"))
        else normalized
    )


def compact(term: str) -> str:
    return re.sub(r"[\s._-]+", "", term.casefold())


def resolve(db: sqlite3.Connection, term: str) -> str:
    ids = {str(r[0]) for r in db.execute("SELECT id FROM skill_inventory")}
    if key(term) in ids:
        return key(term)
    exact = canonical(term)
    if exact in ids:
        return exact
    candidates = {n for n in ids if compact(n) == compact(term)}
    if len(candidates) != 1:
        raise ValueError("Unknown or ambiguous skill")
    return candidates.pop()


def row(db: sqlite3.Connection, skill: str) -> dict[str, Any]:
    r = db.execute("SELECT * FROM skill_inventory WHERE id=?", (skill,)).fetchone()
    return dict(r) if r else {}


def log(db: sqlite3.Connection, skill: str, old: dict[str, Any], source: str) -> None:
    new = row(db, skill)
    if new != old:
        db.execute(
            "INSERT INTO skill_history(skill,at,source,previous,updated) VALUES(?,?,?,?,?)",
            (skill, storage.now(), source, json.dumps(old), json.dumps(new)),
        )


def add(db: sqlite3.Connection, name: str, family: str) -> str:
    skill = canonical(name)
    if not compact(skill) or not family.strip() or not (name + family).isprintable():
        raise ValueError("Use a printable name and category")
    if any(
        compact(skill) == compact(n)
        for n in [
            *tax.ALIASES,
            *INDEX,
            *(r[0] for r in db.execute("SELECT id FROM skill_inventory")),
        ]
    ):
        raise ValueError("Skill or alias already exists")
    db.execute(
        "INSERT INTO skill_inventory(id,name,family,custom) VALUES(?,?,?,1)",
        (skill, name.strip(), family),
    )
    log(db, skill, {}, "manual addition")
    return skill


def edit(
    db: sqlite3.Connection,
    term: str,
    current: str | None = None,
    target: str | None = None,
    notes: str | None = None,
    confirm: bool = False,
    theory: str | None = None,
    theory_target: str | None = None,
) -> None:
    skill = resolve(db, term)
    old = row(db, skill)
    if skill in cleanup.archived(db):
        raise ValueError(
            cleanup.DISPOSITIONS[skill] + ". Edit the canonical skill directly."
        )
    if (
        current is not None
        and current not in LEVELS
        or target not in (*LEVELS, None, "clear")
    ):
        raise ValueError("Invalid proficiency")
    value = current if current is not None else old["current_level"]
    confirm_current = confirm and (
        current is not None or (theory is None and theory_target is None)
    )
    if confirm_current and value is None:
        value = old["inferred"]
    if old["confirmed"] and current is not None and not confirm:
        raise ValueError("Use --confirm to replace a confirmed value")
    if theory is not None or theory_target is not None:
        if "theory" not in old:
            raise ValueError("Run skills refresh --granular first")
        if theory not in (*LEVELS, None) or theory_target not in (
            *LEVELS,
            None,
            "clear",
        ):
            raise ValueError("Invalid theory level")
        if theory and old["theory_confirmed"] and not confirm:
            raise ValueError("Use --confirm to replace confirmed theory")
        t = theory_target or old["theory_target"]
        db.execute(
            "UPDATE skill_inventory SET theory=?,theory_confirmed=?,theory_target=? WHERE id=?",
            (
                theory or old["theory"],
                (confirm and theory is not None) or old["theory_confirmed"],
                None if t == "clear" else t,
                skill,
            ),
        )
    goal = target if target is not None else old["target"]
    db.execute(
        """UPDATE skill_inventory SET current_level=?,target=?,notes=?,confirmed=?,reviewed=? WHERE id=?""",
        (
            value,
            None if goal == "clear" else goal,
            old["notes"] if notes is None else notes,
            confirm_current or old["confirmed"],
            storage.now(),
            skill,
        ),
    )
    log(db, skill, old, "manual")


def reconcile(db: sqlite3.Connection, term: str) -> None:
    """Promote a reviewed identifier only if its destination is vacant."""
    old = row(db, key(term)) or row(db, canonical(term))
    new = canonical(term)
    if (
        not old
        or not old["custom"]
        or new not in FAMILY
        or (new != old["id"] and row(db, new))
    ):
        raise ValueError(
            "Cannot reconcile automatically. Keep both records for review."
        )
    db.execute(
        "UPDATE skill_inventory SET id=?,family=?,custom=0 WHERE id=?",
        (new, FAMILY[new], old["id"]),
    )
    log(db, new, old, "manual reconciliation")


@dataclass
class Candidate:
    name: str
    family: str
    evidence: dict[str, dict[str, str]] = field(default_factory=dict)
    inferred: str = "unknown"
    confidence: str = "unknown"


ACTION = re.compile(
    r"\b(?:built|implemented|developed|designed|engineered|maintained|deployed|ran|trained|analy[sz]ed|created|tested|wrote|optimized)\b",
    re.IGNORECASE,
)
IGNORE = re.compile(
    r"\b(?:aspiring|want to learn|no experience|seeking|interested in|degree in|ph\.?d\.? in|bachelor|certifications?|coursework|did not use|never used|not familiar)\b",
    re.IGNORECASE,
)


def candidates(
    profile: Profile, cvs: dict[str, str], extra: list[str]
) -> dict[str, Candidate]:
    result = {n: Candidate(n, f) for n, f in FAMILY.items()}
    for name in (*profile.experience, *profile.skills):
        skill = canonical(name)
        c = result.setdefault(skill, Candidate(name, "Profile"))
        level = profile.skills.get(name)
        c.evidence["profile.toml"] = {
            "status": "explicit" if level else "background",
            "excerpt": f"{name} = {level}" if level else name,
        }
        if level:
            c.inferred, c.confidence = level, "high"
    custom = {
        canonical(n): n for n in extra if n.strip() and canonical(n) not in FAMILY
    }
    custom.update({k: c.name for k, c in result.items() if k not in FAMILY})
    for source, body in cvs.items():
        if not body.strip() or source == "profile.toml":
            raise ValueError("Invalid or empty CV text")
        for line in re.split(r"[\n•●]|(?<=[.!?])\s+", body):
            line = line.strip()
            if not line or IGNORE.search(line):
                continue
            special_spans = [m.span() for m in tax.EXTRA.finditer(line)]
            hits = {
                detected: m.start()
                for m in MATCH.finditer(line)
                if not any(
                    start <= m.start() and m.end() <= end
                    for start, end in special_spans
                )
                if (
                    detected := identify(
                        m[0], line[max(0, m.start() - 50) : m.end() + 50]
                    )
                )
            }
            for k, name in custom.items():
                if m := re.search(
                    r"(?<!\w)" + re.escape(name) + r"(?!\w)", line, re.IGNORECASE
                ):
                    if k == cleanup.CLOUD and any(
                        a.start() <= m.start() < a.end()
                        for a in cleanup.COMPOSITE_PATTERN.finditer(line)
                    ):
                        continue
                    hits[k] = m.start()
            for skill, pos in hits.items():
                c = result.setdefault(
                    skill, Candidate(custom.get(skill, skill), "Candidate")
                )
                prefix = line[max(0, pos - 110) : pos]
                # The object being measured or classified may not be the technique.
                strong = bool(ACTION.search(prefix)) and not re.search(
                    r"\b(?:for|to classify|to detect|without|rather than)\s+(?:\w+\s+){0,3}$",
                    prefix,
                    re.IGNORECASE,
                )
                if c.evidence.get(source, {}).get("status") == "strong":
                    continue
                c.evidence[source] = {
                    "status": "strong" if strong else "partial",
                    "excerpt": line[max(0, pos - 120) : pos + 150],
                }
                if (
                    strong
                    and c.inferred == "unknown"
                    and (skill not in ("c", "c++") or "C/C++" not in line)
                ):
                    c.inferred, c.confidence = "working", "medium"
                elif c.confidence == "unknown":
                    c.confidence = "low"
    return result


@dataclass
class Counts:
    total: int = 0
    required: int = 0
    preferred: int = 0
    recommended: int = 0
    actionable: int = 0
    uncertain: int = 0
    levels: Counter[str] = field(default_factory=Counter)


def market_counts(s: Snapshot) -> dict[str, dict[str, Counts]]:
    data: dict[str, dict[str, Counts]] = {}
    for p in s.posts:
        for skill, e in p.evidence.items():
            if e.kind == "context":
                continue
            match = re.search(
                r"\b(basic|working|advanced|expert)(?:[- ]level)?(?: proficiency| knowledge| skills)?(?: in| of| with)?\s+"
                + re.escape(e.term)
                + r"(?!\w)",
                e.excerpt,
                re.IGNORECASE,
            )
            for area in ("all", *sorted(p.areas)):
                n = data.setdefault(skill, {}).setdefault(area, Counts())
                n.total += 1
                n.required += e.kind == "required"
                n.preferred += e.kind == "preferred"
                n.recommended += p.recommended
                n.actionable += p.actionable
                n.uncertain += e.confidence != "high"
                if match and e.kind == "required":
                    n.levels[match[1].lower()] += 1
    return data


def encode_counts(counts: dict[str, Counts]) -> str:
    return json.dumps(
        {a: {**vars(n), "levels": dict(n.levels)} for a, n in counts.items()}
    )


def refresh(
    db: sqlite3.Connection,
    profile: Profile,
    cvs: dict[str, str],
    extra: list[str],
    s: Snapshot,
) -> None:
    existing = list(db.execute("SELECT * FROM skill_inventory"))
    granular = db.execute("SELECT version FROM skill_meta").fetchone()[0] == 2
    blocked = set()
    if granular:
        blocked = {
            r[0]
            for r in db.execute("SELECT skill FROM skill_overlay WHERE ambiguous=1")
        }
        for k in tax.SPECIAL:
            db.execute(
                "INSERT OR IGNORE INTO skill_overlay(skill,version,legacy,ambiguous) VALUES(?,?,0,0)",
                (k, tax.VERSION),
            )
    for r in existing:
        if r["custom"] and canonical(r["id"]) in FAMILY:
            raise ValueError(
                f"Review taxonomy collision for {r['id']} with skills reconcile"
            )
    people = candidates(
        profile, cvs, extra + [r["name"] for r in existing if r["custom"]]
    )
    for r in existing:
        people.setdefault(r["id"], Candidate(r["name"], r["family"]))
    if granular:
        for k in tax.SPECIAL:
            people.setdefault(k, Candidate(k, "Specialization"))
        # New CV observations are literal, provisional evidence only.
        for source, body in cvs.items():
            for line in body.splitlines():
                if IGNORE.search(line):
                    continue
                for hit in tax.EXTRA.finditer(line):
                    k = tax.ALIASES[key(hit[0])]
                    if k not in blocked:
                        people[k].evidence[source] = {
                            "status": "partial",
                            "excerpt": line[max(0, hit.start() - 90) : hit.end() + 90],
                        }
                        if people[k].inferred == "unknown":
                            people[k].confidence = "low"
        examples: dict[str, list[dict[str, Any]]] = {}
        s = replace(s, posts=[replace(p, evidence=p.evidence.copy()) for p in s.posts])
        for post in s.posts:
            for k, e in (
                tax.extra(post.job.description or "").items()
                if post.quality == "usable"
                else ()
            ):
                if k not in blocked:
                    post.evidence[k] = e
            if post.quality == "usable":
                for k, e in cleanup.direct(post.job.description or "").items():
                    if k in people and k not in blocked:
                        post.evidence[k] = e
            for k, e in post.evidence.items():
                if e.kind != "context" and len(examples.setdefault(k, [])) < 3:
                    examples[k].append(dict(job=post.id, **vars(e)))
        db.execute("UPDATE skill_overlay SET examples='[]'")
        db.executemany(
            "UPDATE skill_overlay SET examples=? WHERE skill=?",
            [(json.dumps(items), k) for k, items in examples.items()],
        )
    counts = market_counts(s)
    for skill, c in people.items():
        if skill in blocked:
            continue
        old = row(db, skill)
        demand = encode_counts(counts.get(skill, {}))
        db.execute(
            """INSERT INTO skill_inventory(id,name,family,custom,evidence,demand,inferred,confidence)
        VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET evidence=excluded.evidence,
        demand=excluded.demand,inferred=excluded.inferred,confidence=excluded.confidence""",
            (
                skill,
                c.name,
                c.family,
                skill not in FAMILY and skill not in tax.SPECIAL,
                json.dumps(c.evidence),
                demand,
                c.inferred,
                c.confidence,
            ),
        )
        log(db, skill, old, "refresh " + (tax.VERSION if granular else VERSION))
    db.execute(
        "UPDATE skill_meta SET snapshot=?,cvs=?,taxonomy=? WHERE version IN (1,2)",
        (s.stamp, json.dumps(sorted(cvs)), tax.VERSION if granular else VERSION),
    )
