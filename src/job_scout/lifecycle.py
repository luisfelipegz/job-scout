"""Append-only assessment and decision ledgers. Never reinterpret a skip as a label."""

import json
import sqlite3
from collections import Counter
from typing import Any

RULES = "lifecycle-1"
REASONS = (
    "technical",
    "preference",
    "eligibility",
    "timing",
    "seniority",
    "work_authorization",
    "employment_type",
    "other",
)
REJECTED = ("dismissed", "not_qualified", "not_interested")
PAUSED = (*REJECTED, "skipped", "revisit")
SCHEMA = """
CREATE TABLE IF NOT EXISTS historical_apps(
 book TEXT NOT NULL, sheet_row INTEGER PRIMARY KEY, identity TEXT NOT NULL,
 submitted NUMERIC NOT NULL, stage TEXT NOT NULL, job INTEGER UNIQUE REFERENCES jobs,
 status TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS submission_events(
 id INTEGER PRIMARY KEY, identity TEXT NOT NULL, job INTEGER NOT NULL REFERENCES jobs,
 submitted NUMERIC NOT NULL, observed TEXT NOT NULL, origin TEXT NOT NULL,
 UNIQUE(identity,job,submitted));
CREATE TABLE IF NOT EXISTS monitoring(
 run INTEGER PRIMARY KEY REFERENCES runs, snapshot TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS evaluations(
 id INTEGER PRIMARY KEY, job INTEGER NOT NULL REFERENCES jobs, at TEXT NOT NULL,
 rules TEXT NOT NULL, model TEXT NOT NULL, inputs TEXT NOT NULL, content TEXT NOT NULL,
 technical TEXT NOT NULL, eligibility TEXT NOT NULL, priority TEXT NOT NULL,
 queue TEXT NOT NULL, reason TEXT NOT NULL, change TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS evaluation_log ON evaluations(job,id);
CREATE TABLE IF NOT EXISTS decisions(
 id INTEGER PRIMARY KEY, job INTEGER NOT NULL REFERENCES jobs, at TEXT NOT NULL,
 action TEXT NOT NULL, reason TEXT, note TEXT, origin TEXT NOT NULL,
 evaluation INTEGER REFERENCES evaluations);
CREATE INDEX IF NOT EXISTS decision_log ON decisions(job,id);
CREATE TABLE IF NOT EXISTS second_look(
 decision INTEGER PRIMARY KEY REFERENCES decisions, evaluation INTEGER REFERENCES evaluations,
 cause TEXT NOT NULL, at TEXT NOT NULL, announced INTEGER DEFAULT 0);
"""


def baseline(db: sqlite3.Connection) -> None:
    """Keep the exact pre-upgrade projection. Earlier raw events stay authoritative."""
    capture_submissions(db)
    db.execute("""INSERT INTO evaluations(job,at,rules,model,inputs,content,technical,eligibility,priority,queue,reason,change)
    SELECT id,last_seen,'legacy',coalesce(json_extract(assessment,'$.fit.version'),'unknown'),settings,content_hash,
    json_extract(assessment,'$.fit'),coalesce(json_extract(assessment,'$.priority.authorization'),'{}'),
    json_extract(assessment,'$.priority'),queue,coalesce(json_extract(assessment,'$.reason'),''),'imported snapshot'
    FROM jobs WHERE NOT EXISTS(SELECT 1 FROM evaluations WHERE job=jobs.id)""")
    db.execute("""INSERT INTO decisions(job,at,action,origin,evaluation)
    SELECT j.id,j.last_seen,CASE WHEN j.application!='none' THEN 'applied' ELSE j.feedback END,
    'legacy snapshot', (SELECT max(id) FROM evaluations WHERE job=j.id)
    FROM jobs j WHERE (feedback!='unseen' OR application!='none')
    AND NOT EXISTS(SELECT 1 FROM decisions WHERE job=j.id)""")


def decide(
    db: sqlite3.Connection,
    key: int,
    stamp: str,
    action: str,
    reason: str | None,
    note: str | None,
    origin: str,
) -> None:
    previous = db.execute(
        "SELECT action,reason,note FROM decisions WHERE job=? ORDER BY id DESC LIMIT 1",
        (key,),
    ).fetchone()
    if (
        previous
        and tuple(previous) == (action, reason, note)
        and not db.execute(
            "SELECT 1 FROM second_look WHERE decision=(SELECT max(id) FROM decisions WHERE job=?)",
            (key,),
        ).fetchone()
    ):
        return
    db.execute(
        """INSERT INTO decisions(job,at,action,reason,note,origin,evaluation)
    VALUES(?,?,?,?,?,?,(SELECT max(id) FROM evaluations WHERE job=?))""",
        (key, stamp, action, reason, note, origin, key),
    )


def signals(data: dict[str, Any]) -> set[str]:
    return {
        g
        for component in data["components"].values()
        for g in (*component["gaps"], *component["unknown"])
        if "(required)" in g
        or g.startswith("critical:")
        or "specialization unverified" in g
    }


def improvement(
    previous: sqlite3.Row, new: dict[str, Any], settings: str, queue: str
) -> str:
    """Compare with the decision anchor. One invitation at most per decision."""
    if queue == "audit":
        return ""
    before = json.loads(previous["technical"])
    after = new["fit"]
    old_auth = json.loads(previous["eligibility"])
    new_auth = new["priority"]["authorization"]

    def status(auth: dict[str, Any]) -> str:
        states = {x["status"] for x in auth.get("checks", [])}
        if "INELIGIBLE" in states:
            return "blocked"
        return "yes" if states == {"ELIGIBLE"} else "unknown"

    if (
        previous["action"] == "not_interested"
        or previous["decision_reason"] == "preference"
    ):
        return ""
    if status(old_auth) == "blocked" and status(new_auth) != "blocked":
        return "Explicit authorization barrier removed. Verify current eligibility."
    if status(old_auth) != "yes" and status(new_auth) == "yes":
        return "New positive authorization evidence"
    if previous["decision_reason"] == "eligibility":
        return ""
    if (
        before["score"] is not None
        and after["score"] is not None
        and after["score"] - before["score"] >= 10
    ):
        return "Technical fit improved by at least ten points"
    removed = signals(before) - signals(after)
    if (
        removed
        and after["score"] is not None
        and after["score"] >= (before["score"] or 0)
        and not (signals(after) - signals(before))
    ):
        return "Previously unmet requirement resolved: " + min(removed)
    if previous["action"] not in REJECTED:
        if (
            previous["inputs"] != settings
            and previous["queue"] in ("audit", "review")
            and queue == "priority"
        ):
            return "Updated settings or rules now support priority"
        prior = json.loads(previous["priority"])
        if (new["priority"]["value"] or 0) - (prior["value"] or 0) >= 12:
            return "Practical priority improved by at least twelve points"
    return ""


def record(
    db: sqlite3.Connection,
    key: int,
    stamp: str,
    settings: str,
    content: str,
    assessment: str,
    queue: str,
    change: str,
) -> None:
    data = json.loads(assessment)
    p = data["priority"]
    cursor = db.execute(
        """INSERT INTO evaluations(job,at,rules,model,inputs,content,technical,eligibility,priority,queue,reason,change)
    VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            key,
            stamp,
            RULES,
            data["fit"]["version"],
            settings,
            content,
            json.dumps(data["fit"]),
            json.dumps(p["authorization"]),
            json.dumps(p),
            queue,
            data["reason"],
            change,
        ),
    )
    previous = db.execute(
        """SELECT e.*,d.id AS decision,d.action,d.reason AS decision_reason
    FROM decisions d JOIN evaluations e ON e.id=d.evaluation
    WHERE d.id=(SELECT max(id) FROM decisions WHERE job=?)""",
        (key,),
    ).fetchone()
    if not previous or previous["action"] not in PAUSED:
        return
    cause = improvement(previous, data, settings, queue)
    if cause:
        db.execute(
            "INSERT OR IGNORE INTO second_look(decision,evaluation,cause,at) VALUES(?,?,?,?)",
            (previous["decision"], cursor.lastrowid, cause, stamp),
        )


def second(
    db: sqlite3.Connection, groups: dict[int, int], *, announce: bool = False
) -> list[str]:
    applied = {
        groups.get(k, k)
        for (k,) in db.execute("SELECT id FROM jobs WHERE application!='none'")
    }
    applied.update(historical(db, groups))
    latest = {}
    for key, did in db.execute(
        "SELECT job,max(id) FROM decisions GROUP BY job ORDER BY max(id)"
    ):
        latest[groups.get(key, key)] = did
    lines = []
    for r in db.execute("""SELECT j.*,s.cause,s.decision,s.announced,d.action FROM second_look s
        JOIN decisions d ON d.id=s.decision JOIN jobs j ON j.id=d.job
        JOIN sources src ON src.source=j.source AND src.board=j.board
        WHERE j.queue!='audit' AND j.misses=0 AND src.access='public' AND src.status='active' ORDER BY j.id""").fetchall():
        key = r["id"]
        group = groups.get(key, key)
        if (
            group in applied
            or latest.get(group) != r["decision"]
            or (announce and r["announced"])
        ):
            continue
        # Suppress stale improvements after a regression, even on manual inspection.
        anchor = db.execute(
            """SELECT e.*,d.action,d.reason AS decision_reason FROM decisions d JOIN evaluations e ON e.id=d.evaluation WHERE d.id=?""",
            (r["decision"],),
        ).fetchone()
        cause = improvement(
            anchor, json.loads(r["assessment"]), r["settings"], r["queue"]
        )
        if not cause:
            continue
        job = json.loads(r["posting"])
        lines.append(
            f"#{key} {job['company']} | {job['title']} | {r['action']} | {cause} | {job['url']}"
        )
        if announce:
            db.execute(
                "UPDATE second_look SET announced=1 WHERE decision=?", (r["decision"],)
            )
    return lines


def summary(db: sqlite3.Connection, groups: dict[int, int]) -> str:
    """One current outcome per identity. Preserve missing reasons as unknown."""
    outcomes = {}
    for key, action, reason in db.execute(
        "SELECT job,action,reason FROM decisions ORDER BY id"
    ):
        outcomes[groups.get(key, key)] = (action, reason or "unspecified")
    for (key,) in db.execute("SELECT id FROM jobs WHERE application!='none'"):
        outcomes[groups.get(key, key)] = (
            "application recorded",
            "stage tracked separately",
        )
    counts = Counter(outcomes.values())
    return (
        "\n".join(
            f"{action} | {reason} | {n}"
            for (action, reason), n in sorted(counts.items())
            if action != "unseen"
        )
        or "No recorded decisions."
    )


def historical(db: sqlite3.Connection, groups: dict[int, int]) -> set[int]:
    """Matched tracker submissions suppress recommendations without changing stages."""
    return {
        groups.get(k, k)
        for (k,) in db.execute("SELECT job FROM historical_apps WHERE job IS NOT NULL")
    }


def capture_submissions(db: sqlite3.Connection) -> None:
    """Preserve verified observations across tracker refreshes, independent of stage."""
    db.execute("""INSERT OR IGNORE INTO submission_events(identity,job,submitted,observed,origin)
        SELECT identity,job,submitted,strftime('%Y-%m-%dT%H:%M:%SZ','now'),'reconciled'
        FROM historical_apps WHERE status='verified' AND job IS NOT NULL""")
    if db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='sheet_sync'"
    ).fetchone():
        db.execute("""INSERT OR IGNORE INTO submission_events(identity,job,submitted,observed,origin)
            SELECT json_extract(link.value,'$.identity'),CAST(link.key AS INTEGER),
            json_extract(link.value,'$.date'),strftime('%Y-%m-%dT%H:%M:%SZ','now'),'linked'
            FROM sheet_sync, json_each(state,'$.links') link JOIN jobs j ON j.id=CAST(link.key AS INTEGER)""")
