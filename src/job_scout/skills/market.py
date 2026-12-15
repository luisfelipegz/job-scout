"""Read one consistent production snapshot without invoking migrations or scoring."""

import argparse
import json
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from job_scout import daily, registry, storage
from job_scout.expansion.analysis import metrics
from job_scout.expansion.sources import Listing
from job_scout.models import JobPosting

from .extract import Evidence, extract


@dataclass
class Posting:
    id: int
    employer: str
    job: JobPosting
    platforms: set[str]
    areas: set[str]
    recommended: bool
    actionable: bool
    quality: str
    evidence: dict[str, Evidence]


def quality(body: str | None) -> str:
    text = (body or "").strip()
    if not text:
        return "missing"
    if len(text) < 180 or len(text.split()) < 25:
        return "short"
    if text.endswith(("...", "…", "[truncated]")):
        return "possible truncation"
    return "usable"


@dataclass
class Snapshot:
    stamp: str
    raw: int
    posts: list[Posting]


def representative(jobs: dict[int, JobPosting]) -> int:
    """Prefer usable, longer descriptions and break ties by stable ID."""
    return max(
        jobs,
        key=lambda i: (
            quality(jobs[i].description) == "usable",
            len(jobs[i].description or ""),
            -i,
        ),
    )


def snapshot(db: sqlite3.Connection, settings: daily.Settings) -> Snapshot:
    run = db.execute(
        "SELECT id,started,incomplete FROM runs WHERE mode='daily' ORDER BY id DESC LIMIT 1"
    ).fetchone()
    if not run or run["incomplete"]:
        raise ValueError(
            "A completed latest daily scan is needed for a consistent report."
        )
    now = datetime.fromisoformat(run["started"])
    groups, _ = registry.link(db, persist=False)
    rows = {
        r["id"]: r
        for r in db.execute("""SELECT j.*,e.official_name,p.original,p.confidence
        FROM jobs j JOIN sources s USING(source,board)
        JOIN employers e ON s.employer=e.id LEFT JOIN publication p ON p.job=j.id
        WHERE j.misses=0 AND s.status='active' AND s.access='public' ORDER BY j.id""")
    }
    active = defaultdict(list)
    for k in rows:
        active[groups[k]].append(k)
    areas: dict[int, set[str]] = defaultdict(set)
    for k, area in db.execute("SELECT job,category FROM discovery"):
        if k in rows:
            areas[groups[k]].add(area)
    chosen = daily.available(
        db,
        {k: "cached" for k, r in rows.items() if r["queue"] != "audit"},
        groups,
        settings.timing,
        now,
        settings.search,
    )
    recommended = {groups[k]: k for k, _ in chosen}
    posts = []
    for group, ids in active.items():
        jobs = {k: storage.restore(rows[k]["posting"]) for k in ids}
        # Never borrow evidence from an inactive row or count location copies twice.
        k = representative(jobs)
        job = jobs[k]
        actionable = False
        if group in recommended:
            rid = recommended[group]
            r = rows[rid]
            assessment = json.loads(r["assessment"])
            assessment["queue"] = r["queue"]
            item = Listing(jobs[rid], "active", original=jobs[rid].url)
            actionable = metrics(
                rid,
                item,
                assessment,
                settings,
                settings.access,
                now,
                r["original"],
                r["confidence"],
            )["actionable"]
        status = quality(job.description)
        posts.append(
            Posting(
                k,
                rows[k]["official_name"],
                job,
                {jobs[i].source for i in ids},
                areas[group],
                group in recommended,
                actionable,
                status,
                extract(job.description or "") if status == "usable" else {},
            )
        )
    return Snapshot(f"run {run['id']} · {run['started']}", len(rows), posts)


def load(path: Path = storage.DATABASE) -> Snapshot:
    settings = daily.load_settings(
        argparse.Namespace(
            profile=Path("private/profile.toml"),
            search=Path("private/search.toml"),
            priority=None,
        )
    )
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        return snapshot(db, settings)


@dataclass
class Demand:
    skill: str
    posts: list[Posting]
    balanced: float

    @property
    def employers(self) -> Counter[str]:
        return Counter(p.employer for p in self.posts)

    @property
    def areas(self) -> Counter[str]:
        return Counter(a for p in self.posts for a in p.areas)

    def examples(self, limit: int = 2) -> list[Posting]:
        unique: dict[str, Posting] = {}
        for p in sorted(
            self.posts,
            key=lambda p: (
                p.evidence[self.skill].kind != "required",
                not p.actionable,
                p.id,
            ),
        ):
            unique.setdefault(p.employer, p)
        return list(unique.values())[:limit]


def demand(posts: list[Posting]) -> list[Demand]:
    total = Counter(p.employer for p in posts if p.quality == "usable")
    by_skill: dict[str, list[Posting]] = defaultdict(list)
    for p in posts:
        for skill, e in p.evidence.items():
            if e.kind != "context":
                by_skill[skill].append(p)
    result = [
        Demand(skill, hits, sum(1 / total[p.employer] for p in hits) / len(total))
        for skill, hits in by_skill.items()
    ]
    return sorted(result, key=lambda d: (-len(d.posts), -len(d.employers), d.skill))
