"""Targeted inventory repair. No propagation of ability or CV evidence."""

import json
import re
import sqlite3
from dataclasses import replace

from job_scout import storage

from .extract import FAMILY, Evidence, extract
from .market import Snapshot
from .taxonomy import VERSION

FEATURE = "feature engineering"
CLOUD = "cloud computing"
COMPOSITE = "distributed/cloud computing"
TRANSFORMERS = "transformers"
MODELS = "transformer models"
COMPOSITE_PATTERN = re.compile(
    r"\bdistributed\s*/\s*cloud[ -]computing\b", re.IGNORECASE
)
DIRECT = re.compile(r"\b(?:feature[ -]engineering|cloud[ -]computing)\b", re.IGNORECASE)
# Explicit, immutable dispositions in the existing append-only history.
DISPOSITIONS = {
    COMPOSITE: "archive: ambiguous composite of distributed computing and cloud computing",
    TRANSFORMERS: "superseded: transformer models (verified ML profile terminology)",
}


def archived(db: sqlite3.Connection) -> set[str]:
    return {
        r[0]
        for r in db.execute(
            "SELECT skill,source FROM skill_history WHERE source IN (?,?)",
            tuple(DISPOSITIONS.values()),
        )
        if DISPOSITIONS.get(r[0]) == r[1]
    }


def direct(body: str) -> dict[str, Evidence]:
    """Literal custom concepts only, excluding the ambiguous slash expression."""
    if not DIRECT.search(body):
        return {}
    # Keep the original excerpts, skipping only composite spans during matching.
    return extract(
        body,
        matcher=DIRECT,
        lookup={FEATURE: FEATURE, CLOUD: CLOUD},
        excluded=tuple(m.span() for m in COMPOSITE_PATTERN.finditer(body)),
    )


def repair(
    db: sqlite3.Connection, snapshot: Snapshot, *, verified_ml: bool = False
) -> None:
    """Run inside inventory.connection(write=True) after inspecting source provenance."""
    from . import inventory as inv

    meta = db.execute("SELECT version,snapshot FROM skill_meta").fetchone()
    if meta[0] != 2 or meta[1] != snapshot.stamp:
        raise ValueError("Use the matching granular inventory snapshot")
    posts = [
        replace(p, evidence=direct(p.job.description or ""))
        for p in snapshot.posts
        if p.quality == "usable"
    ]
    counts = inv.market_counts(replace(snapshot, posts=posts))
    for skill in (FEATURE, CLOUD):
        old = inv.row(db, skill)
        if not old:
            continue
        family = old["family"]
        if skill == FEATURE and family == "EXACT_FAMILY_NAME":
            family = FAMILY[MODELS]
        demand = inv.encode_counts(counts.get(skill, {}))
        if family == old["family"] and json.loads(demand) == json.loads(old["demand"]):
            continue
        db.execute(
            "UPDATE skill_inventory SET family=?,demand=? WHERE id=?",
            (family, demand, skill),
        )
        inv.log(db, skill, old, "taxonomy cleanup: direct phrase demand and family")
        examples = [
            dict(job=p.id, **vars(p.evidence[skill]))
            for p in posts
            if skill in p.evidence and p.evidence[skill].kind != "context"
        ]
        db.execute(
            """INSERT INTO skill_overlay(skill,version,legacy,ambiguous,examples)
            VALUES(?,?,0,0,?) ON CONFLICT(skill) DO UPDATE SET examples=excluded.examples""",
            (skill, VERSION, json.dumps(examples[:3])),
        )
    inactive = archived(db)
    for skill, reason in DISPOSITIONS.items():
        original = inv.row(db, skill)
        if (
            not original
            or skill in inactive
            or original["current_level"] is not None
            or original["theory"] is not None
            or original["confirmed"]
            or original["theory_confirmed"]
        ):
            continue
        if not db.execute(
            "SELECT 1 FROM skill_overlay WHERE skill=? AND ambiguous=1", (skill,)
        ).fetchone():
            continue
        if skill == TRANSFORMERS:
            source = json.loads(original["evidence"]).get("profile.toml", {})
            if (
                not verified_ml
                or source.get("excerpt") != skill
                or source.get("status") != "background"
                or not inv.row(db, MODELS)
            ):
                continue
        db.execute(
            """INSERT INTO skill_history(skill,at,source,previous,updated)
            VALUES(?,?,?,?,?)""",
            (
                skill,
                storage.now(),
                reason,
                json.dumps(original),
                json.dumps({**original, "disposition": reason}),
            ),
        )
