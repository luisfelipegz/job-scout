"""Private, single-writer SQLite history for the local pilot."""

import hashlib
import json
import os
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit

from job_scout import freshness, lifecycle
from job_scout.models import JobPosting
from job_scout.views import Opportunity

DATABASE = Path("private/job-scout.sqlite3")
SCHEMA = (
    """
CREATE TABLE runs(id INTEGER PRIMARY KEY, started TEXT NOT NULL, mode TEXT NOT NULL,
    incomplete INTEGER NOT NULL DEFAULT 0, digest TEXT);
CREATE TABLE scans(run INTEGER REFERENCES runs, source TEXT, board TEXT, status TEXT,
    received INTEGER, invalid INTEGER, errors TEXT, PRIMARY KEY(run,source,board));
CREATE TABLE jobs(
    id INTEGER PRIMARY KEY, source TEXT NOT NULL, board TEXT NOT NULL, external_id TEXT NOT NULL,
    first_seen TEXT NOT NULL, last_seen TEXT NOT NULL, seen_run INTEGER REFERENCES runs,
    misses INTEGER NOT NULL DEFAULT 0, canonical TEXT NOT NULL,
    content_hash TEXT NOT NULL, posting TEXT NOT NULL, settings TEXT NOT NULL,
    assessment TEXT NOT NULL, queue TEXT NOT NULL,
    feedback TEXT NOT NULL DEFAULT 'unseen', application TEXT NOT NULL DEFAULT 'none',
    UNIQUE(source,board,external_id));
CREATE INDEX canonical_links ON jobs(canonical);
CREATE TABLE events(id INTEGER PRIMARY KEY, job INTEGER NOT NULL REFERENCES jobs,
    at TEXT NOT NULL, run INTEGER REFERENCES runs, kind TEXT NOT NULL, snapshot TEXT,
    assessment TEXT, note TEXT);
CREATE INDEX job_events ON events(job,id);
PRAGMA user_version = 1;
"""
    + freshness.SCHEMA
    + lifecycle.SCHEMA
)


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


@contextmanager
def database(
    path: Path = DATABASE, *, create: bool = False
) -> Iterator[sqlite3.Connection]:
    """Keep a single local writer lease even across individual board commits."""
    if path.parent.is_symlink() or path.is_symlink():
        raise ValueError("Refusing a symlink for private storage.")
    if create:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fresh = not path.exists()
    if fresh:
        if not create:
            raise ValueError("No local history. Run daily first.")
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600)
        os.close(fd)
    else:
        if path.stat().st_size == 0:
            raise ValueError("Empty history file. Check your backup before continuing.")
        if os.name == "posix" and path.stat().st_mode & 0o077:
            raise ValueError("Database permissions must be owner-only (chmod 600).")
    import fcntl

    lease = os.fdopen(
        os.open(str(path) + ".lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600),
        "r+b",
    )
    try:
        fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        lease.close()
        raise ValueError("Another local pilot command is running.") from exc
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=rw", uri=True, timeout=2)
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA foreign_keys=ON")
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version == 0 and fresh:
            db.executescript("BEGIN IMMEDIATE;" + SCHEMA + "COMMIT;")
        elif version != 1:
            raise ValueError("Unsupported database version. History left intact.")
        from job_scout.registry import SCHEMA as registry_schema

        db.executescript(
            "BEGIN IMMEDIATE;"
            + registry_schema
            + freshness.SCHEMA
            + lifecycle.SCHEMA
            + "COMMIT;"
        )
        with db:
            lifecycle.baseline(db)
            missing_dates = db.execute("""SELECT id FROM jobs
              WHERE NOT EXISTS (SELECT 1 FROM publication WHERE job=jobs.id)""").fetchall()
            for (key,) in missing_dates:
                r = db.execute(
                    "SELECT id,posting,first_seen,last_seen FROM jobs WHERE id=?",
                    (key,),
                ).fetchone()
                freshness.observe(
                    db,
                    r["id"],
                    restore(r["posting"]),
                    r["first_seen"],
                    r["last_seen"],
                    None,
                )
        yield db
        db.commit()
    finally:
        db.close()
        lease.close()


def canonical(url: str) -> str:
    """Remove tracking parameters but retain identifiers in query strings."""
    parts = urlsplit(url)
    params = sorted(
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if not k.lower().startswith("utm_")
        and k.lower() not in {"gh_src", "ref", "source"}
    )
    return (
        parts.netloc.lower()
        + parts.path.rstrip("/")
        + "?"
        + urlencode(params)
        + ("#" + parts.fragment if parts.fragment else "")
    )


def fingerprint(job: JobPosting) -> str:
    fields = asdict(job)
    if not job.employment_type:
        fields.pop("employment_type")
    if not fields["requisition_id"]:
        fields.pop("requisition_id")
    fields.pop("updated_at")
    fields.pop("published_at")
    fields["url"] = canonical(job.url)
    for key, value in fields.items():
        if isinstance(value, str):
            fields[key] = " ".join(value.split())
    return hashlib.sha256(json.dumps(fields, sort_keys=True).encode()).hexdigest()


def restore(snapshot: str) -> JobPosting:
    values = json.loads(snapshot)
    for field in ("updated_at", "published_at"):
        if values[field]:
            values[field] = datetime.fromisoformat(values[field])
    return JobPosting(**values)


def find(db: sqlite3.Connection, job: JobPosting) -> sqlite3.Row | None:
    row: sqlite3.Row | None = db.execute(
        "SELECT * FROM jobs WHERE source=? AND board=? AND external_id=?",
        (job.source, job.board_id, job.job_id),
    ).fetchone()
    return row


def record(
    db: sqlite3.Connection,
    run: int,
    job: JobPosting,
    old: sqlite3.Row | None,
    result: Opportunity | None,
    settings: str,
    digest: str,
    *,
    offline: bool = False,
) -> tuple[int, str]:
    stamp = now()
    payload = json.dumps(asdict(job), default=str)
    if result:
        assessment = json.dumps(
            {
                "fit": asdict(result.fit),
                "decision": asdict(result.decision),
                "priority": asdict(result.priority),
                "reason": result.reason,
            }
        )
        queue = result.queue
    elif old:
        assessment, queue = old["assessment"], old["queue"]
    else:
        raise ValueError("New posting needs an assessment.")
    if old is None:
        cur = db.execute(
            """INSERT INTO jobs(source,board,external_id,first_seen,last_seen,seen_run,
          canonical,content_hash,posting,settings,assessment,queue) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                job.source,
                job.board_id,
                job.job_id,
                stamp,
                stamp,
                run,
                canonical(job.url),
                digest,
                payload,
                settings,
                assessment,
                queue,
            ),
        )
        key = cur.lastrowid
        assert key is not None
        event = "new"
    else:
        key = old["id"]
        event = "unchanged"
        if old["settings"] != settings:
            event = "rescored"
        if old["content_hash"] != digest:
            event = "changed"
        if old["misses"] >= 2 and not offline:
            event = "reopened"
        if not offline:
            db.execute(
                "UPDATE jobs SET last_seen=?,seen_run=?,misses=0,posting=?,content_hash=?,canonical=? WHERE id=?",
                (stamp, run, payload, digest, canonical(job.url), key),
            )
        if result:
            db.execute(
                "UPDATE jobs SET settings=?,assessment=?,queue=? WHERE id=?",
                (settings, assessment, queue, key),
            )
    if result:
        changes = []
        if old is not None:
            if old["content_hash"] != digest:
                changes.append("posting content")
            if old["settings"] != settings:
                changes.append("preferences, profile or rules")
        lifecycle.record(
            db,
            key,
            stamp,
            settings,
            digest,
            assessment,
            queue,
            ", ".join(changes) or event,
        )
    if not offline:
        freshness.observe(db, key, job, old["first_seen"] if old else stamp, stamp, run)
    if event != "unchanged":
        db.execute(
            "INSERT INTO events(job,at,run,kind,snapshot,assessment) VALUES(?,?,?,?,?,?)",
            (
                key,
                stamp,
                run,
                event,
                None if event == "rescored" else payload,
                assessment,
            ),
        )
    return key, event


def missing(db: sqlite3.Connection, run: int, source: str, board: str) -> int:
    """Called only for a complete scan. No closure claim after a single absence."""
    rows = db.execute(
        """UPDATE jobs SET misses=misses+1 WHERE source=? AND board=?
                      AND seen_run!=? AND misses<2 RETURNING id,misses""",
        (source, board, run),
    ).fetchall()
    closed = [(r["id"], now(), run) for r in rows if r["misses"] == 2]
    db.executemany(
        "INSERT INTO events(job,at,run,kind) VALUES(?,?,?,'possibly closed')", closed
    )
    return len(closed)


FEEDBACK = (
    "unseen",
    "interested",
    "dismissed",
    "revisit",
    "skipped",
    "not_qualified",
    "not_interested",
)
APPLICATION = (
    "none",
    "applied",
    "recruiter_screen",
    "assessment",
    "on_hold",
    "interview",
    "offer",
    "rejected",
    "withdrawn",
    "accepted",
)


def track(
    db: sqlite3.Connection,
    key: int,
    feedback: str | None,
    application: str | None,
    note: str | None,
    *,
    reason: str | None = None,
    origin: str = "local",
) -> None:
    if reason and (reason not in lifecycle.REASONS or feedback is None):
        raise ValueError("A reason requires a valid feedback decision")
    if not db.execute("SELECT 1 FROM jobs WHERE id=?", (key,)).fetchone():
        raise ValueError("Unknown local posting ID.")
    if (
        feedback is not None
        and feedback not in FEEDBACK
        or application is not None
        and application not in APPLICATION
    ):
        raise ValueError("Invalid tracking value.")
    if not (feedback or application or note):
        raise ValueError("Supply --feedback, --application or --note.")
    db.execute(
        """UPDATE jobs SET feedback=coalesce(?,feedback),application=coalesce(?,application)
                  WHERE id=?""",
        (feedback, application, key),
    )
    if feedback:
        lifecycle.decide(db, key, now(), feedback, reason, note, origin)
    if application == "applied":
        lifecycle.decide(db, key, now(), "applied", None, note, origin)
    kind = " ".join(x for x in (feedback, application) if x) or "note"
    db.execute(
        "INSERT INTO events(job,at,kind,note) VALUES(?,?,?,?)", (key, now(), kind, note)
    )
