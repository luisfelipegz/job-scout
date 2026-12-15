"""Read-only review order for unknown ratings, independent of learning value."""

import argparse
import sqlite3
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from job_scout import accessibility as a
from job_scout.discovery import AREAS
from job_scout.portfolio import Context, Filters, select
from job_scout.priority import local_policy

from . import inventory, taxonomy


@dataclass
class Item:
    skill: str
    rating: a.Rating
    broad: bool
    jobs: set[int] = field(default_factory=set)
    relevant: set[int] = field(default_factory=set)
    required: set[int] = field(default_factory=set)
    preferred: set[int] = field(default_factory=set)
    contextual: set[int] = field(default_factory=set)
    narrower: set[int] = field(default_factory=set)
    direct: set[int] = field(default_factory=set)
    direct_required: set[int] = field(default_factory=set)
    direct_preferred: set[int] = field(default_factory=set)
    example: tuple[int, str] | None = None
    example_priority: tuple[bool, ...] = ()

    def order(self) -> tuple[int, int, int, int, int, bool, str]:
        return (
            -len(self.relevant & self.direct_required),
            -len(self.direct & self.relevant),
            -len(self.direct_preferred),
            -len(self.direct),
            -len(self.jobs),
            self.broad,
            self.skill,
        )


def collect(
    contexts: dict[int, Context], jobs: Sequence[a.Analysis], known: dict[str, a.Rating]
) -> list[Item]:
    items: dict[str, Item] = {}
    for job in jobs:
        k = job.job_id
        for r in job.requirements:
            skill = r.skill
            if not skill or skill not in known or skill in taxonomy.UNCLEAR:
                continue
            rating = known[skill]
            if r.dimension:
                if getattr(rating, r.dimension) != "unknown":
                    continue
            elif "unknown" not in (rating.practical, rating.theoretical):
                continue
            item = items.setdefault(skill, Item(skill, rating, taxonomy.broad(skill)))
            item.jobs.add(k)
            if contexts[k].tier in ("strong", "relevant"):
                item.relevant.add(k)
            if r.importance == "required":
                item.required.add(k)
            if r.importance == "preferred":
                item.preferred.add(k)
            # A shared excerpt is a possible overlap, never evidence of competence.
            overlap = any(
                other.skill != skill
                and other.skill in taxonomy.descendants(skill)
                and other.evidence.term in r.evidence.excerpt
                and r.evidence.term in other.evidence.excerpt
                for other in job.requirements
            )
            contextual = r.mapping.startswith("ML context")
            if overlap:
                item.narrower.add(k)
            if contextual:
                item.contextual.add(k)
            if not overlap and not contextual:
                item.direct.add(k)
                if r.importance == "required":
                    item.direct_required.add(k)
                elif r.importance == "preferred":
                    item.direct_preferred.add(k)
            priority = (
                not overlap and not contextual,
                k in item.relevant,
                r.importance == "required",
                r.dimension is not None,
                any(
                    f"experience {prep} {r.evidence.term}".casefold()
                    in r.evidence.excerpt.casefold()
                    for prep in ("in", "with")
                ),
            )
            if priority > item.example_priority:
                item.example_priority = priority
                item.example = (k, r.evidence.excerpt)
    return sorted(items.values(), key=Item.order)


def queue(db: sqlite3.Connection, filters: Filters) -> list[Item]:
    latest = db.execute(
        "SELECT incomplete FROM runs WHERE mode='daily' ORDER BY id DESC LIMIT 1"
    ).fetchone()
    if not latest or latest[0]:
        raise ValueError("A completed latest daily scan is required")
    meta = db.execute("SELECT version FROM skill_meta").fetchone()
    if not meta or meta[0] != 2:
        raise ValueError("Granular inventory required")
    known = a.ratings(db)
    contexts, _ = select(db, filters, local_policy(None, Path("private/profile.toml")))
    return collect(contexts, [a.analyze(db, k, known=known) for k in contexts], known)


def main(argv: Sequence[str]) -> int:
    p = argparse.ArgumentParser(prog="job_scout skills calibration-queue")
    p.add_argument("--top", type=int, default=1)
    p.add_argument("--category", choices=AREAS)
    p.add_argument("--tier", choices=["strong", "relevant", "lower", "unscored"])
    args = p.parse_args(argv)
    if args.top < 1:
        p.error("--top must be positive")
    try:
        with inventory.connection() as db:
            items = queue(db, Filters(category=args.category, tier=args.tier))
    except (ValueError, sqlite3.Error, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(
        f"{len(items)} competencies to assess · unknown ratings are information gaps only"
    )
    print(
        "ID | practical | theoretical | scope | postings | relevant+strong | required | preferred | contextual | narrower nearby | direct relevant required"
    )
    for item in items[: args.top]:
        print(
            " | ".join(
                map(
                    str,
                    (
                        item.skill,
                        item.rating.practical,
                        item.rating.theoretical,
                        "broad" if item.broad else "specific",
                        len(item.jobs),
                        len(item.relevant),
                        len(item.required),
                        len(item.preferred),
                        len(item.contextual),
                        len(item.narrower),
                        -item.order()[0],
                    ),
                )
            )
        )
    if items and items[0].example:
        k, excerpt = items[0].example
        print(f"Next assessment · {items[0].skill} · example #{k}\n{excerpt}")
        print("Use skills edit --help to record your own assessment.")
    return 0
