"""Read-only, canonical discovery coverage, independent of model training."""

import json
import re
import sqlite3
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from job_scout import daily, registry, storage
from job_scout.calibration.refresh import places
from job_scout.locations import Geography
from job_scout.sheets.plan import urlkey, urls
from job_scout.sheets.reconcile import match


@dataclass
class Coverage:
    counts: Counter[str] = field(default_factory=Counter)
    jobs: set[int] = field(default_factory=set)
    relevant: set[int] = field(default_factory=set)
    employers: set[int] = field(default_factory=set)
    sources: dict[str, set[int]] = field(default_factory=lambda: defaultdict(set))


def measure(db: sqlite3.Connection, policy: Geography) -> Coverage:
    result = Coverage()
    groups, _ = registry.link(db, persist=False)
    excluded = daily.tracked_groups(db, groups)
    tags: dict[int, set[str]] = defaultdict(set)
    for i, area in db.execute("SELECT job,category FROM discovery"):
        tags[groups[i]].add(area)
    for board in db.execute("SELECT * FROM health WHERE status='active'"):
        result.counts["boards"] += 1
        if board["latest"] == "complete":
            result.counts["successful boards"] += 1
            result.counts["board " + board["source"]] += 1
            result.employers.add(board["employer"])
    for row in db.execute(
        "SELECT j.*,s.employer FROM jobs j JOIN sources s USING(source,board) ORDER BY id"
    ):
        if row["misses"]:
            result.counts["one miss" if row["misses"] == 1 else "possibly closed"] += 1
            continue
        group = groups[row["id"]]
        result.counts["active records"] += 1
        if group in result.jobs:
            continue
        result.jobs.add(group)
        provider = row["source"]
        result.counts["active " + provider] += 1
        info = json.loads(row["assessment"])
        if info["priority"]["geo"]["state"] != "yes":
            continue
        result.counts["US"] += 1
        if not tags[group]:
            continue
        result.relevant.add(group)
        result.counts["relevant " + provider] += 1
        result.counts["US tagged " + row["queue"]] += 1
        labels = ["family " + t for t in tags[group]]
        if row["queue"] != "audit" and group not in excluded:
            labels.append("untracked US tagged recommendations")
        job = storage.restore(row["posting"])
        if targeted(job.title, job.description or ""):
            labels.append("US tagged occupational titles")
            if row["queue"] != "audit" and group not in excluded:
                labels.append("US tagged occupational recommendations")
                labels.append("occupational " + row["queue"])
        for city, state in places(job.location or "", policy):
            labels.extend(["state " + state, "place " + city + ", " + state])
        for label in set(labels):
            result.counts[label] += 1
            result.sources[label].add(row["employer"])
    result.counts.update(
        {
            "employers": len(result.employers),
            "active": len(result.jobs),
            "US tagged": len(result.relevant),
            "duplicate records": result.counts["active records"] - len(result.jobs),
        }
    )
    return result


def comparison(old: Coverage, new: Coverage, path: Path) -> None:
    labels = sorted(old.counts.keys() | new.counts.keys())
    lines = [
        "# Discovery comparison",
        "One record per linked group. US = stored geography yes. Relevant = US plus at least one discovery tag, including audit jobs. Places and families overlap. City labels are not geocoded metros. Employer counts apply to family, place and untracked recommendation rows.",
        "",
        f"New relevant groups: {len(new.relevant - old.jobs)}",
        "",
        "Metric|Before|After|Change|Current employers",
        "---|---:|---:|---:|---:",
    ]
    for k in labels:
        lines.append(
            f"{k.replace('|', '/')} | {old.counts[k]} | {new.counts[k]} | {new.counts[k] - old.counts[k]:+} | {len(new.sources[k]) if k in new.sources else ''}"
        )
    path.write_text("\n".join(lines) + "\n")


def referral_key(url: str) -> str:
    """Diagnostic only. Preserve case of requisition IDs and opaque paths."""
    parts = url.removeprefix("www.").split("/")
    if len(parts) > 2 and parts[0] == "jobs.ashbyhq.com":
        parts[1] = parts[1].casefold()
    return "/".join(parts)


def recall(
    db: sqlite3.Connection, records: dict[int, list[Any]]
) -> dict[int, tuple[str, int | None]]:
    """Unique direct URL with job ID. Keep name-only matches as review candidates."""
    groups, _ = registry.link(db, persist=False)
    verified = defaultdict(set)
    for i, raw in db.execute("SELECT id,posting FROM jobs WHERE misses=0"):
        j = storage.restore(raw)

        u = referral_key(urlkey(j.url))
        if j.job_id and j.job_id in re.split(r"[/#?=&]", u):
            verified[u].add(groups[i])
    keys = {n: {referral_key(u) for u in urls(str(r[7]))} for n, r in records.items()}
    freq = Counter(x for values in keys.values() for x in values)
    review = {m.row: m for m in match(db, records)}
    output: dict[int, tuple[str, int | None]] = {}
    for n, links in keys.items():
        matched = {i for u in links for i in verified[u]}
        if len(matched) == 1 and all(freq[u] == 1 for u in links):
            output[n] = ("URL", next(iter(matched)))
        elif matched or review[n].candidates:
            output[n] = ("review", None)
        else:
            output[n] = ("not resolved", None)
    return output


NOISE = re.compile(
    r"\b(?:research participants?|research participation|participants? wanted|type of participation|freelance|independent contractor|task-based|ai trainers?|ai training|talent pool|interns?|internship|co-op)\b",
    re.IGNORECASE,
)


def targeted(title: str, description: str) -> bool:
    """Narrow diagnostic for occupational roles, independent of production ranking."""
    from job_scout.discovery import NON_ROLE, TECHNICAL

    return bool(
        TECHNICAL.search(title)
        and not NON_ROLE.search(title)
        and not NOISE.search(title)
        and not re.search(
            r"\b(?:type of participation|task-based freelance|freelance opportunity|independent contractor position)\b",
            description,
            re.IGNORECASE,
        )
    )
