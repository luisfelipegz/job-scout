"""Read-only Statistics worker. No model loading, scoring or training."""

import hashlib
import json
import re
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path
from typing import Any

import training_qualifications as qa
from application_bank import DATABASE, visible_applications
from job_scout import registry
from job_scout.posting_identity import name, urls
from job_scout.skills.extract import extract
from job_scout.skills.market import quality
from lead_bank import LEADS, queues
from skill_bank import INVENTORY, display_name
from training_features import level
from training_final import current

Row = dict[str, Any]
WEIGHT = {"Applied": 3, "Priority": 2, "Review": 1}


def readonly(path: Path) -> sqlite3.Connection:
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    return db


def select_jobs(
    legacy: Path, applications: Path, leads: Path
) -> tuple[dict[int, tuple[str, str]], Counter[str]]:
    """Require a verified application link or one matching URL and employer/title."""
    apps = visible_applications(applications)
    active = queues(leads, applications)
    selected: dict[int, tuple[str, str]] = {}
    missing: Counter[str] = Counter()
    with closing(readonly(legacy)) as db:
        groups, _ = registry.link(db, persist=False)
        verified = dict(
            db.execute(
                "SELECT identity,job FROM historical_apps WHERE status='verified' AND job IS NOT NULL"
            )
        )
        posts = {
            r[0]: (name(r[1], r[2]), r[3])
            for r in db.execute(
                """SELECT id,json_extract(posting,'$.company'),json_extract(posting,'$.title'),canonical FROM jobs"""
            )
        }
        index: dict[str, set[int]] = defaultdict(set)
        for key, (_, url) in posts.items():
            index[url].add(key)
        local: dict[int, str] = {}
        # Archived snapshots can supply text only for an independently matched application.
        with closing(readonly(leads)) as web:
            for key, raw in web.execute(
                "SELECT job_id, fields FROM leads WHERE job_id < 0"
            ):
                row = json.loads(raw)
                body = row.get("Original description") or ""
                if hashlib.sha256(body.encode()).hexdigest() != row.get(
                    "Description SHA-256"
                ):
                    continue
                links = urls(row.get("Application URL") or "")
                links.update(
                    k
                    for k in json.loads(row.get("Source keys") or "[]")
                    if not k.startswith("[")
                )
                pair = name(row["Employer"], row["Job title"])
                matches = {
                    groups.get(i, i)
                    for url in links
                    for i in index[url]
                    if posts[i][0] == pair
                }
                if len(matches) == 1:
                    groups[key] = matches.pop()
                local[key] = body
                posts[key] = (pair, "")
                for url in links:
                    index[url].add(key)

        def add(key: int | None, source: str) -> None:
            if key is None or key not in posts:
                missing[source] += 1
                return
            body = (
                local[key]
                if key < 0
                else db.execute(
                    "SELECT json_extract(posting,'$.description') FROM jobs WHERE id=?",
                    (key,),
                ).fetchone()[0]
            )
            if quality(body) != "usable":
                missing[source] += 1
                return
            selected.setdefault(groups.get(key, key), (source, body))

        for identity, (company, title, _, app_urls, *_) in apps.items():
            pair = name(company, title)
            candidates = {
                i for url in urls(app_urls) for i in index[url] if posts[i][0] == pair
            }
            if identity in verified:
                candidates.add(verified[identity])
            unique = {groups.get(i, i) for i in candidates}
            add(min(candidates) if len(unique) == 1 else None, "Applied")
        for source in ("Priority", "Review"):
            for lead in active[source]:
                add(int(lead["Job Scout ID"]), source)
    return selected, missing


def rank(
    jobs: dict[int, tuple[str, str]], skills: Row, evidence: dict[str, set[str]]
) -> list[Row]:
    counts: Counter[str] = Counter()
    required: Counter[str] = Counter()
    points: Counter[str] = Counter()
    actions: dict[str, set[str]] = defaultdict(set)
    for source, body in jobs.values():
        req = {k: v for k, v in extract(body).items() if v.kind != "context"}
        mentions: dict[str, int] = {}
        gaps: dict[str, int] = {}
        for group in qa.groups(body, req, skills, evidence):
            if group["kind"] == "not_required":
                continue
            clause = body[slice(*group["span"])]
            if re.search(
                r"\b(?:industry exposure|internship experience)\b",
                clause,
                re.IGNORECASE,
            ):
                continue
            alternatives = len(group["names"]) > 1
            importance = (
                1
                if alternatives
                else {"mandatory": 3, "preferred": 2}.get(group["kind"], 1)
            )
            for key in group["names"]:
                if key not in skills or key not in req:
                    continue
                # An uncertain or conflicting extraction never establishes a deficit.
                expected = {"required": 3, "preferred": 2}.get(req[key].kind)
                weight = importance if importance == expected else 1
                mentions[key] = max(weight, mentions.get(key, 0))
                if group["ok"] is True:
                    continue
                action = "Review"
                # A domain of application (e.g. "AI for robotics") does not
                # establish a specific capability or its required depth.
                context = re.search(
                    rf"\b(?:for|within|applied to)\s+{re.escape(req[key].term)}\b",
                    clause,
                    re.IGNORECASE,
                )
                if weight > 1 and group["ok"] is False and not context:
                    if not group["absent"]:
                        action = "Improve"
                    elif key not in evidence["direct"] | evidence["theory"]:
                        action = "Acquire"
                actions[key].add(action)
                gaps[key] = max(
                    gaps.get(key, 0), weight * (1 if action == "Review" else 2)
                )
        for key, importance in mentions.items():
            counts[key] += 1
            required[key] += int(importance == 3)
            points[key] += WEIGHT[source] * gaps.get(key, 0)

    def recommendation(k: str) -> str:
        definite = actions[k] - {"Review"}
        return next(iter(definite)) if len(definite) == 1 else "Review"

    def order(k: str) -> tuple[int, int, str, str]:
        return -points[k], -counts[k], skills[k]["name"].casefold(), k

    return [
        {
            "Skill": display_name(skills[k]["name"]),
            "Jobs": counts[k],
            "Required": required[k],
            "Practical": (level(skills[k], "practical") or "unknown").capitalize(),
            "Action": recommendation(k),
        }
        for k in sorted(actions, key=order)[:12]
    ]


def report(
    legacy: Path = INVENTORY, applications: Path = DATABASE, leads: Path = LEADS
) -> Row:
    jobs, missing = select_jobs(legacy, applications, leads)
    skills = current(legacy)
    # current() verifies the published support snapshot and accompanying review.
    path = next(
        (legacy.parent / "qualification/support-1").glob("*/results.json"), None
    )
    evidence = qa.links(
        json.loads(path.read_bytes()) if path else {"reviews": [], "results": []}
    )
    return {
        "used": Counter(source for source, _ in jobs.values()),
        "missing": missing,
        "rows": rank(jobs, skills, evidence),
    }


if __name__ == "__main__":
    print(json.dumps(report()))
