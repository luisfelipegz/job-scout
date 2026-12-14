"""Build offline choice data from existing decisions. No scorer or model writes."""

import json
import os
import sqlite3
import tempfile
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from job_scout import registry
from job_scout.eligibility import Assessment, Check
from job_scout.ranking import SKILLS
from job_scout.sheets.workbook import EPOCH


@dataclass
class Event:
    event: str
    job: int
    group: int
    employer: int
    at: str
    observed: str
    origin: str
    action: str
    reason: str | None
    target: str | None = None
    label: int | None = None
    quality: str = "unlabeled"
    exclusion: str = ""
    snapshot: dict[str, Any] = field(default_factory=dict)
    split: str = "excluded"
    weight: float = 0.0


def label(event: Event) -> None:
    """Targets describe explicit technical feedback or observed user preference."""
    action, reason = event.action, event.reason
    if action == "applied":
        event.target, event.label, event.quality = "preference", 1, "behavioral"
    elif reason == "technical" and action in ("interested", "not_qualified"):
        event.target, event.label, event.quality = (
            "technical",
            int(action == "interested"),
            "explicit",
        )
    elif action == "interested" and reason in (None, "preference"):
        event.target, event.label, event.quality = "preference", 1, "explicit"
    elif (
        action == "not_interested"
        and reason in (None, "preference")
        or action in ("skipped", "dismissed")
        and reason == "preference"
    ):
        event.target, event.label, event.quality = "preference", 0, "explicit"
    else:
        event.exclusion = "no directional label"


def features(db: sqlite3.Connection, e: sqlite3.Row) -> dict[str, Any]:
    """Use only the immutable evaluation. Keep scores and exposure out of predictors."""
    fit = json.loads(e["technical"])
    p = json.loads(e["priority"])
    checks = json.loads(e["eligibility"]).get("checks", [])
    evidence = {
        f"{part}_{kind}": len(values[kind])
        for part, values in fit["components"].items()
        for kind in ("matches", "gaps", "unknown")
    }
    evidence.update(
        {
            "skill:" + skill: 1
            for match in fit["components"].get("skills", {}).get("matches", [])
            if (skill := match.partition(" (")[0]) in (*SKILLS, "r")
        }
    )
    # Only use a uniquely identifiable assessment recorded at the same time.
    recorded = db.execute(
        "SELECT assessment FROM events WHERE job=? AND at=? AND assessment IS NOT NULL",
        (e["job"], e["at"]),
    ).fetchall()
    if len(recorded) == 1:
        saved = json.loads(recorded[0][0])
        if saved.get("fit") == fit:
            evidence.update(
                {
                    "category:" + k: 1
                    for k in saved.get("decision", {}).get("categories", {})
                }
            )
    return {
        "evaluation": e["id"],
        "assessed": e["at"],
        "model": e["model"],
        "rules": e["rules"],
        "inputs": e["inputs"],
        "content": e["content"],
        "queue": e["queue"],
        "technical": evidence,
        "coverage": fit["coverage"],
        "eligibility": str(Assessment(tuple(Check(**c) for c in checks)).status),
        "location": p["geo"]["state"],
        "seniority": p["level"]["state"],
        "baselines": {
            "fit": fit["score"],
            "priority": p["value"],
            "skill_count": evidence.get("skills_matches", 0),
        },
    }


def collect(db: sqlite3.Connection) -> list[Event]:
    groups, _ = registry.link(db, persist=False)
    employers = dict(
        db.execute("SELECT id,employer FROM jobs JOIN sources USING(source,board)")
    )
    events = []
    current = {
        tuple(r)
        for r in db.execute(
            "SELECT identity,job FROM historical_apps WHERE status='verified'"
        )
    }
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='sheet_sync'").fetchone():
        current.update(
            tuple(r)
            for r in db.execute("""SELECT json_extract(l.value,'$.identity'),CAST(l.key AS INTEGER)
        FROM sheet_sync,json_each(state,'$.links') l""")
        )
    submitted = set()
    for row in db.execute("SELECT * FROM submission_events ORDER BY id"):
        key = row["job"]
        group = groups[key]
        submitted.add(group)
        day = EPOCH + timedelta(days=row["submitted"])
        ev = Event(
            f"submission-{row['id']}",
            key,
            group,
            employers[key],
            day.isoformat(),
            row["observed"],
            row["origin"],
            "applied",
            None,
        )
        events.append(ev)
        label(ev)
        # A sheet date has no time. Require evidence before the earliest possible
        # local midnight worldwide, never a same-day or subsequent assessment.
        cutoff = datetime(day.year, day.month, day.day, tzinfo=UTC) - timedelta(
            hours=14
        )
        past = db.execute(
            """SELECT * FROM evaluations WHERE job=? AND rules!='legacy'
        AND julianday(at)<julianday(?) ORDER BY julianday(at) DESC,id DESC LIMIT 1""",
            (key, cutoff.isoformat()),
        ).fetchone()
        if (row["identity"], key) not in current:
            ev.exclusion = "superseded or ambiguous match"
        elif day.isoformat() > row["observed"][:10]:
            ev.exclusion = "unverified submission date"
        elif past is None:
            ev.exclusion = "no pre-submission evaluation"
        else:
            ev.snapshot = features(db, past)
    for row in db.execute("SELECT * FROM decisions ORDER BY id"):
        key = row["job"]
        ev = Event(
            f"decision-{row['id']}",
            key,
            groups[key],
            employers[key],
            row["at"],
            row["at"],
            row["origin"],
            row["action"],
            row["reason"],
        )
        events.append(ev)
        label(ev)
        anchor = db.execute(
            "SELECT * FROM evaluations WHERE id=? AND job=?", (row["evaluation"], key)
        ).fetchone()
        if (
            anchor
            and anchor["rules"] != "legacy"
            and datetime.fromisoformat(anchor["at"]) <= datetime.fromisoformat(ev.at)
        ):
            ev.snapshot = features(db, anchor)
        if ev.origin != "local":
            ev.exclusion = "import time only"
        elif ev.action == "applied" and ev.group in submitted:
            ev.exclusion = "use dated application"
        elif not ev.snapshot:
            ev.exclusion = "no decision-time evaluation"
    return sorted(events, key=lambda e: e.at)


def partition(events: list[Event]) -> str | None:
    """One first signal per target/group. Hold out later days and unseen groups."""
    eligible = []
    seen = set()
    for e in sorted(events, key=lambda e: e.at):
        if e.exclusion:
            continue
        key = (e.group, e.target)
        if key in seen:
            e.exclusion = "repeat group and target"
            continue
        seen.add(key)
        eligible.append(e)
    days = sorted({e.at[:10] for e in eligible})
    boundary = days[len(days) * 4 // 5] if len(days) >= 2 else None
    prior: set[int] = set()
    for e in eligible:
        if not boundary or e.at[:10] < boundary:
            prior.add(e.group)
            if boundary and e.observed[:10] >= boundary:
                e.exclusion = "not yet observed at cutoff"
            else:
                e.split = "train"
        elif e.group in prior:
            e.exclusion = "group already seen before cutoff"
        else:
            e.split = "test"
    counts = Counter((e.target, e.employer) for e in eligible if e.split == "train")
    for e in eligible:
        if e.split == "train":
            e.weight = 1 / counts[e.target, e.employer]
    return boundary


def example(e: Event) -> dict[str, Any]:
    """Allowlist predictors. Keep decisions, ranks and eligibility out of X."""
    return {
        "event": e.event,
        "group": e.group,
        "target": e.target,
        "y": e.label,
        "weight": e.weight if e.split == "train" else 1.0,
        "x": e.snapshot["technical"],
    }


def save(folder: Path, events: list[Event], report: str) -> None:
    """Atomically replace owner-only private files, never write notes or raw postings."""
    if folder.resolve() != Path.cwd() / folder or folder.is_symlink():
        raise ValueError("Refusing redirected output")
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    files = {"report.txt": report + "\n"}
    for name in ("events", "train", "test"):
        files[name + ".jsonl"] = "".join(
            json.dumps(asdict(e) if name == "events" else example(e), sort_keys=True)
            + "\n"
            for e in events
            if name == "events" or e.split == name
        )
    for name, body in files.items():
        with tempfile.NamedTemporaryFile(
            dir=folder, mode="w", encoding="utf8", delete=False
        ) as tmp:
            tmp.write(body)
        os.replace(tmp.name, folder / name)
