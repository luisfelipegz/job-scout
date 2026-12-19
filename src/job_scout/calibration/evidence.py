"""Experimental, read-only candidate evidence for offline experiments.

Inputs are competency identifiers, never raw job text. Only an exact active ID
returns ratings. A possible alias is a review hint, not permission to score it.
"""

import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Literal

from job_scout import accessibility, storage
from job_scout.skills import cleanup, inventory, taxonomy
from job_scout.skills.extract import INDEX, key


@dataclass(frozen=True)
class Origin:
    sequence: int
    at: str
    source: str


@dataclass(frozen=True)
class Dimension:
    level: str
    confirmed: bool
    origin: Origin | None


@dataclass(frozen=True)
class Competency:
    canonical_id: str
    practical: Dimension
    theoretical: Dimension


@dataclass(frozen=True)
class Lookup:
    status: Literal["exact", "alias", "ambiguous", "archived", "missing"]
    evidence: Competency | None = None
    suggested_id: str | None = None


@dataclass(frozen=True)
class ExperimentalEvidence:
    competencies: Mapping[str, Competency]
    taxonomy_version: str | None
    _names: Mapping[str, frozenset[str]]
    _archived: frozenset[str]
    _ambiguous: frozenset[str]

    def lookup(self, term: str) -> Lookup:
        normalized = key(term)
        if normalized in self._archived:
            return Lookup("archived")
        if normalized in self._ambiguous:
            return Lookup("ambiguous")
        candidates = self._names.get(normalized, frozenset())
        if len(candidates) > 1:
            return Lookup("ambiguous")
        if term in self.competencies:
            return Lookup("exact", self.competencies[term])
        if candidates:
            return Lookup("alias", suggested_id=next(iter(candidates)))
        return Lookup("missing")


def _origins(db: sqlite3.Connection) -> dict[tuple[str, str], tuple[str, Origin]]:
    """Last actual rating/confirmation transition, ignoring note-only edits."""
    result: dict[tuple[str, str], tuple[str, Origin]] = {}
    for row in db.execute("""
        SELECT seq,skill,at,source,
          json_extract(previous,'$.current_level') old_p,
          json_extract(previous,'$.confirmed') old_pc,
          json_extract(previous,'$.theory') old_t,
          json_extract(previous,'$.theory_confirmed') old_tc,
          json_extract(updated,'$.current_level') p,
          json_extract(updated,'$.confirmed') pc,
          json_extract(updated,'$.theory') t,
          json_extract(updated,'$.theory_confirmed') tc
        FROM skill_history ORDER BY seq
    """):
        for field in ("p", "t"):
            if (row[field], row[field + "c"]) != (
                row["old_" + field],
                row["old_" + field + "c"],
            ):
                if not row[field + "c"]:
                    result.pop((row["skill"], field), None)
                    continue
                origin = Origin(row["seq"], row["at"], row["source"])
                result[row["skill"], field] = (row[field], origin)
    return result


def load_evidence(path: Path = storage.DATABASE) -> ExperimentalEvidence:
    """Read a consistent inventory snapshot without migration, scoring or caching."""
    with inventory.connection(path) as db:
        meta = db.execute("SELECT version,taxonomy FROM skill_meta").fetchone()
        if not meta or meta["version"] != 2:
            raise ValueError(
                "Experimental evidence requires granular inventory version 2"
            )
        archived = frozenset(map(key, cleanup.archived(db)))
        ambiguous = frozenset(
            taxonomy.UNCLEAR
            | {
                key(r[0])
                for r in db.execute("SELECT skill FROM skill_overlay WHERE ambiguous=1")
            }
        )
        ratings = accessibility.ratings(db)
        origins = _origins(db)
        records: dict[str, Competency] = {}
        names: dict[str, set[str]] = {}

        def dimension(skill: str, field: str, level: str, flag: int) -> Dimension:
            if flag not in (0, 1) or level not in inventory.LEVELS:
                raise ValueError("Invalid inventory rating or confirmation flag")
            event = origins.get((skill, field))
            origin = event[1] if flag and event and event[0] == level else None
            return Dimension(level, bool(flag), origin)

        for row in db.execute(
            "SELECT id,name,confirmed,theory_confirmed FROM skill_inventory ORDER BY id"
        ):
            skill = row["id"]
            if (
                skill not in ratings
                or key(skill) in ambiguous
                or key(skill) in archived
            ):
                continue
            rating = ratings[skill]
            records[skill] = Competency(
                skill,
                dimension(skill, "p", rating.practical, row["confirmed"]),
                dimension(skill, "t", rating.theoretical, row["theory_confirmed"]),
            )
            for name in (skill, row["name"]):
                names.setdefault(key(name), set()).add(skill)
        # No fuzzy matching, stemming, relationship traversal or profile fallback.
        for aliases in (INDEX, taxonomy.ALIASES):
            for alias, target in aliases.items():
                if target in records:
                    names.setdefault(alias, set()).add(target)
        return ExperimentalEvidence(
            MappingProxyType(records),
            meta["taxonomy"],
            MappingProxyType({n: frozenset(ids) for n, ids in names.items()}),
            archived,
            ambiguous,
        )
