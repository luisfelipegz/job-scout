"""Preview, guard the initial write and reconcile ambiguous API outcomes."""

import json
import sqlite3
from datetime import datetime
from typing import Any

from job_scout import lifecycle, storage
from job_scout.sheets import google
from job_scout.sheets.google import Data, Google
from job_scout.sheets.plan import Action, Plan, build, digest
from job_scout.sheets.workbook import LEADS, STAGES, Book


def state_for(db: sqlite3.Connection, key: str) -> Data:
    if not db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='sheet_sync'"
    ).fetchone():
        return {}
    row = db.execute("SELECT state FROM sheet_sync WHERE book=?", (key,)).fetchone()
    if not row:
        return {}
    data: Data = json.loads(row[0])
    return data


def commit(
    db: sqlite3.Connection, key: str, data: Data, updates: list[list[Any]]
) -> None:
    with db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS sheet_sync(book TEXT PRIMARY KEY,state TEXT NOT NULL)"
        )
        for k, feedback, stage, note, *annotation in updates:
            reason = annotation[0] if annotation else None
            if reason and not feedback and not stage:
                # A standalone observation is not a decision or training label.
                db.execute(
                    "INSERT INTO events(job,at,kind,note) VALUES(?,?,?,?)",
                    (k, storage.now(), f"sheets note/{reason}", note),
                )
            else:
                storage.track(
                    db, k, feedback, stage, note, reason=reason, origin="sheets"
                )
        db.execute(
            "INSERT OR REPLACE INTO sheet_sync VALUES(?,?)", (key, json.dumps(data))
        )

        lifecycle.capture_submissions(db)


def verify(book: Book, journal: Data) -> bool:
    target = book.tabs.get(LEADS)
    expected = journal["state"]
    if not target or target.id != expected["sheet"] or book.total != journal["total"]:
        return False
    seen = set()
    for i in range(2, target.size + 1):
        row = target.row(i, 16)
        if not row[0]:
            continue
        sid = str(row[0])
        if "notes" in expected and expected["notes"].get(sid, digest("")) != digest(
            target.val(i, 16)
        ):
            return False
        if sid in seen or expected["leads"].get(sid) != {
            "hash": digest(row[:14]),
            "status": row[14],
            "synced": row[15],
        }:
            return False
        seen.add(sid)
    for link in expected["links"].values():
        record = book.records.get(link["row"])
        if (
            not record
            or STAGES.get(record[11]) != link["stage"]
            or digest([record[0], record[1], record[2], record[7], record[9]])
            != link["identity"]
        ):
            return False
    return seen == set(expected["leads"])


def report(plan: Plan, stamp: str) -> Data:
    return {
        "as_of": stamp,
        "dashboard_before": plan.total,
        "dashboard_after": plan.total + plan.added,
        "changes": plan.changes,
        "warnings": plan.warnings,
        "conflicts": plan.conflicts,
        "local_changes": plan.local,
        "requests": plan.requests,
    }


def sync(
    db: sqlite3.Connection,
    key: str,
    api: Google | None,
    *,
    dry: bool = False,
    approval: str | None = None,
    action: Action | None = None,
    snapshot: Data | None = None,
    daily_only: bool = False,
) -> str:
    state = state_for(db, key)
    if daily_only and not state:
        raise ValueError("Initialize Sheets with a reviewed preview first.")
    if snapshot is not None and not dry:
        raise ValueError("Snapshots are preview-only.")
    if api is None and snapshot is None:
        raise ValueError("No workbook supplied.")
    if snapshot is None:
        assert api is not None
        snapshot = api.request()
    book = Book(snapshot, key)
    pending = google.ROOT / "pending.json"
    if pending.exists():
        journal = google.read("pending.json")
        if journal["key"] != key:
            raise ValueError("Unresolved sync for another workbook.")
        if digest(state) == digest(journal["state"]):
            if not dry:
                pending.unlink()
        elif verify(book, journal):
            if dry:
                return "Previous write verified. Run sync to finalize local state only."
            if journal["local_before"] != local_hash(db, journal["updates"]):
                raise ValueError(
                    "Tracking changed during recovery. Review pending.json."
                )
            commit(db, key, journal["state"], journal["updates"])
            pending.unlink()
            return "Recovered prior write without resending."
        else:
            raise ValueError(
                "Unconfirmed write. Compare pending.json with Sheets before retrying. No automatic resend."
            )
    stamp = storage.now()
    if approval:
        preview = google.read("preview.json")
        if (
            preview["key"] != key
            or preview["token"] != approval
            or (
                datetime.fromisoformat(stamp) - datetime.fromisoformat(preview["stamp"])
            ).total_seconds()
            > 900
        ):
            raise ValueError("Invalid or expired approval. Repeat the live dry run.")
        stamp = preview["stamp"]
    plan = build(db, book, state, stamp, action)
    code = digest([key, plan.signature(), stamp])[:16]
    output = f"Dashboard {book.total} → {book.total + plan.added}. Leads {len(plan.state['leads'])}. Remote requests {len(plan.requests)}. Local updates {len(plan.local)}."
    details = report(plan, stamp)
    if not daily_only:
        google.save("plan.json", details)
    if plan.conflicts:
        raise ValueError("Conflicts. Nothing written. " + " ".join(plan.conflicts))
    if dry:
        if api is not None:
            google.save("preview.json", {"key": key, "token": code, "stamp": stamp})
            output += f" Approval code {code} (15 minutes)."
        return "\n".join(
            [
                output,
                *plan.warnings,
                *plan.changes,
                "Full details in private/sheets/plan.json",
            ]
        )
    if (not state or action or approval) and approval != code:
        raise ValueError(
            "Run sync --dry-run first. Review, then repeat without --dry-run and pass --approve CODE."
        )
    assert api is not None
    if plan.requests:
        # Never blindly replay a write after a timeout. Read back and reconcile.
        if len(json.dumps(plan.requests).encode()) > 1800000:
            raise ValueError("Plan too large. Review before reducing the batch.")
        fresh = api.request()
        confirmation = build(db, Book(fresh, key), state, stamp, action)
        if confirmation.conflicts or confirmation.signature() != plan.signature():
            raise ValueError("Workbook changed during planning. Repeat dry run.")
        journal = {
            "key": key,
            "state": plan.state,
            "updates": plan.local,
            "total": plan.total + plan.added,
            "local_before": local_hash(db, plan.local),
        }
        google.save("backup-" + stamp.replace(":", "-") + ".json", fresh)
        google.save("pending.json", journal)
        api.request(plan.requests)
        if not verify(Book(api.request(), key), journal):
            raise ValueError("Readback mismatch. Inspect pending.json before retrying.")
    if state != plan.state or plan.local:
        commit(db, key, plan.state, plan.local)
    if pending.exists():
        pending.unlink()
    return "\n".join([output, *plan.warnings])


def local_hash(db: sqlite3.Connection, updates: list[list[Any]]) -> str:
    return digest(
        [
            list(
                db.execute(
                    "SELECT feedback,application FROM jobs WHERE id=?", (u[0],)
                ).fetchone()
            )
            for u in updates
        ]
    )
