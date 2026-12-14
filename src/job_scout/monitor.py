"""Passive local diagnostics. Only complete discovery runs establish baselines."""

import json
import sqlite3
from collections import Counter, defaultdict
from typing import Any

from job_scout import lifecycle
from job_scout.discovery import AREAS
from job_scout.eligibility import Assessment, Check, Status


def outcomes(db: sqlite3.Connection, groups: dict[int, int]) -> dict[str, int]:
    """Count the first explicit subsequent decision, never absence as rejection."""
    pending: dict[int, list[int]] = defaultdict(list)
    tally: Counter[str] = Counter()
    for job, decision in db.execute(
        """SELECT job,d.id FROM second_look s JOIN decisions d ON s.decision=d.id WHERE announced=1"""
    ):
        pending[groups.get(job, job)].append(decision)
    total = sum(map(len, pending.values()))
    for job, decision, action in db.execute(
        "SELECT job,id,action FROM decisions ORDER BY id"
    ):
        invitations = pending.get(groups.get(job, job), [])
        while invitations and min(invitations) < decision:
            invitations.remove(min(invitations))
            tally[action] += 1
    tally["no subsequent decision"] = sum(map(len, pending.values()))
    tally["announced"] = total
    return dict(tally)


def snapshot(
    db: sqlite3.Connection, groups: dict[int, int], ranked: list[tuple[int, str]]
) -> dict[str, Any]:
    tags: dict[int, set[str]] = defaultdict(set)
    for key, area in db.execute("SELECT job,category FROM discovery"):
        tags[key].add(area)
    employers: Counter[str] = Counter()
    areas: Counter[str] = Counter()
    scores: Counter[str] = Counter()
    auth: Counter[str] = Counter()
    queues: dict[str, str] = {}
    verify = []
    top: list[str] = []
    for key, queue in ranked:
        company, title, raw = db.execute(
            """SELECT json_extract(posting,'$.company'),json_extract(posting,'$.title'),assessment FROM jobs WHERE id=?""",
            (key,),
        ).fetchone()
        data = json.loads(raw)
        score = data["fit"]["score"]
        scores[
            "unscored"
            if score is None
            else "80+"
            if score >= 80
            else "50–79"
            if score >= 50
            else "<50"
        ] += 1
        status = Assessment(
            tuple(Check(**v) for v in data["priority"]["authorization"]["checks"])
        ).status
        auth[status] += 1
        if status == Status.UNKNOWN:
            verify.append(key)
        if queue in ("priority", "asap") and len(top) < 3:
            top.append(f"#{key} {company} — {title} ({status})")
        employers[company] += 1
        areas.update(tags[key] or {"untagged"})
        queues[str(groups[key])] = queue
    tracked = {
        groups[k]
        for (k,) in db.execute(
            "SELECT id FROM jobs WHERE feedback!='unseen' OR application!='none'"
        )
    }
    matched = lifecycle.historical(db, groups)
    applied = {
        groups[k]
        for (k,) in db.execute("SELECT id FROM jobs WHERE application!='none'")
    }
    return {
        "queues": queues,
        "employers": employers,
        "areas": areas,
        "scores": scores,
        "authorization": auth,
        "verify": verify,
        "top": top,
        "tracker": db.execute("SELECT count(*) FROM historical_apps").fetchone()[0],
        "matched": len(matched),
        "applications": len(matched | applied),
        "missing": len(set(groups.values()) - tracked - matched),
        "feedback": lifecycle.summary(db, groups),
        "stages": dict(
            db.execute(
                "SELECT stage,count(*) FROM historical_apps GROUP BY stage"
            ).fetchall()
        ),
        "decisions": Counter(
            (action + " / " + (reason or "unspecified"))
            for action, reason in db.execute(
                "SELECT action,reason FROM decisions WHERE action!='unseen'"
            )
        ),
        "second": outcomes(db, groups),
    }


def stability(old: dict[str, str], new: dict[str, str]) -> str:
    common = old.keys() & new.keys()
    total = len(old.keys() | new.keys())
    moved = sum(old[k] != new[k] for k in common)
    return (
        "Both queues empty"
        if not total
        else f"Overlap {len(common) / total:.1%} | entered {len(new) - len(common)} | left {len(old) - len(common)} | changed queue {moved}"
    )


def report(
    db: sqlite3.Connection,
    groups: dict[int, int],
    ranked: list[tuple[int, str]],
    *,
    run: int | None = None,
    detail: bool = False,
) -> str:
    data = snapshot(db, groups, ranked)
    previous = db.execute(
        "SELECT run,snapshot FROM monitoring WHERE run<? ORDER BY run DESC LIMIT 1",
        (run or 2**63 - 1,),
    ).fetchone()
    if run is not None:
        db.execute(
            "INSERT OR IGNORE INTO monitoring VALUES(?,?)",
            (run, json.dumps(data, sort_keys=True)),
        )
    queues = data["queues"]
    counts = Counter(queues.values())
    employers = Counter(data["employers"])
    areas = data["areas"]

    def fmt(values: dict[str, int]) -> str:
        return (
            ", ".join(
                f"{k} {v}"
                for k, v in sorted(values.items(), key=lambda item: (-item[1], item[0]))
            )
            or "none"
        )

    lines = [
        f"Active recommendations {len(queues)} | ASAP {counts['asap']} | priority {counts['priority']} | review {counts['review']}",
        f"Employers {len(employers)} | top share {max(employers.values(), default=0) / max(1, len(queues)):.1%} | categories {len(set(areas) & set(AREAS))}/{len(AREAS)}",
        "Authorization " + fmt(data["authorization"]) + " | fit " + fmt(data["scores"]),
        f"Compared with daily #{previous[0]} — "
        + stability(json.loads(previous[1])["queues"], queues)
        if previous
        else "Stability pending a previous complete daily snapshot.",
    ]
    lines.append(
        f"Applied posting groups {data['applications']} | decision events {sum(data['decisions'].values())} | reconsideration alerts {data['second']['announced']} (lifetime)"
    )
    if detail:
        lines.extend(
            [
                "Top priority",
                *data["top"],
                "Verify authorization (first five) "
                + (", ".join(f"#{k}" for k in data["verify"][:5]) or "none"),
                "Employers " + fmt(employers),
                "Overlapping categories " + fmt(areas),
                f"Tracker rows {data['tracker']} | verified local groups {data['matched']} | applied groups including local {data['applications']}",
                f"No recorded decision (all local groups) {data['missing']}",
                "Tracker stages (rows) " + fmt(data["stages"]),
                "Decision events " + fmt(data["decisions"]),
                "Latest local feedback",
                data["feedback"],
                "Second Look, first subsequent decision — " + fmt(data["second"]),
            ]
        )
    return "\n".join(lines)
