"""Offline preview of redundant Website observations. The CLI opens only read-only connections."""

import argparse
import hashlib
import json
import sqlite3
from collections import Counter
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from job_scout import daily, storage
from lead_bank import Lead, Submissions, archive_origin, selection
from web_archives import checks, verified
from web_discovery import readonly


@dataclass(frozen=True)
class Finding:
    duplicate: int
    original: int
    action: str
    reason: str
    snapshots: tuple[str, str]


def decision(
    old: Lead, lead: Lead, check: dict[str, str], posting: str, settings: daily.Settings
) -> tuple[str, str]:
    job = storage.restore(posting)
    if (
        any(
            r.get(field)
            for r in (old, lead)
            for field in (
                "Web queue",
                "Notes",
                "Fit rating",
                "Feedback / Rejection Reason",
                "Suggested CV",
                "Qualification check",
                "Gmail alerts",
            )
        )
        or lead.get("Lead status") != "New"
        or old.get("Lead status") not in {"New", "Archived"}
    ):
        return "inspect", "manual or additional evidence"
    if (
        not job.description
        or job.description != lead.get("Original description")
        or hashlib.sha256(job.description.encode()).hexdigest()
        != lead.get("Description SHA-256")
        or any(
            (
                r.get("Employer"),
                r.get("Job title"),
                r.get("Location"),
                r.get("Application URL"),
            )
            != (job.company, job.title, job.location or "", job.url)
            for r in (old, lead)
        )
    ):
        return "inspect", "posting details changed"
    result = settings.assess(job)
    if (
        result.queue not in {"review", "priority"}
        or result.fit.score is None
        or result.priority.value is None
    ):
        return "suppress", "no longer passes normal screening"
    if verified(old, check):
        return (
            "inspect",
            f"{result.queue}: verified return, retain one visible pending canonical review",
        )
    if (
        old["Archive reason"] != "Temporarily unavailable"
        or check.get("state") != old["Archive reason"]
        or check.get("url") != job.url
        or not check.get("detail", "").endswith("/ feed present")
        or check.get("checked") != old.get("Checked UTC")
        or not old.get("Archived UTC")
        or lead.get("Retrieved UTC", "") <= old["Archived UTC"]
    ):
        return "inspect", "insufficient prior availability evidence"
    return (
        "suppress",
        f"{result.queue}: identical posting already in feed at temporary outage, no verified reopening",
    )


def preview(
    db: sqlite3.Connection,
    legacy: sqlite3.Connection,
    history: Submissions,
    settings: daily.Settings,
    evidence: dict[str, dict[str, str]],
) -> list[Finding]:
    records = {
        k: (raw, link)
        for k, raw, link in db.execute(
            "SELECT job_id,fields,application_ref FROM leads"
        )
    }
    findings = []
    for group, row in selection(db, history):
        if (
            group not in {"Review", "Priority"}
            or row.get("Discovery sources") != "Website"
            or row.get("Enrichment confidence")
        ):
            continue
        key = int(row["Job Scout ID"])
        if key >= 0 or not row.get("Source job ID"):
            continue
        matches = legacy.execute(
            "SELECT id,posting FROM jobs WHERE source=? AND board=? AND external_id=?",
            (row["Source"], row["Source board ID"], row["Source job ID"]),
        ).fetchall()
        for original, posting in matches:
            if original not in records:
                continue
            raw, link = records[original]
            old = json.loads(raw)
            if archive_origin(old) != "automatic":
                continue
            action, reason = ("inspect", "linked or ambiguous identity")
            if (
                not link
                and len(matches) == 1
                and old.get("Job Scout ID") == str(original)
            ):
                action, reason = decision(
                    old, row, evidence.get(str(original), {}), posting, settings
                )
            findings.append(
                Finding(key, original, action, reason, (raw, records[key][0]))
            )
    return findings


def reconcile_copy(db: sqlite3.Connection, findings: list[Finding]) -> int:
    """Apply only to an isolated in-memory backup. Reject stale decisions atomically."""
    if db.execute("PRAGMA database_list").fetchone()[2]:
        raise ValueError("Use an in-memory backup only")
    count = 0
    with db:
        db.execute("BEGIN IMMEDIATE")
        for f in findings:
            if f.action != "suppress":
                continue
            row = json.loads(f.snapshots[1])
            row["Duplicate of"] = str(f.original)
            row["Duplicate reason"] = f.reason
            saved = json.dumps(row, sort_keys=True)
            for key, expected in zip(
                (f.original, f.duplicate), f.snapshots, strict=True
            ):
                raw, link = db.execute(
                    "SELECT fields,application_ref FROM leads WHERE job_id=?", (key,)
                ).fetchone()
                if link or (
                    raw != expected and not (key == f.duplicate and raw == saved)
                ):
                    raise ValueError("Stale reconciliation preview")
            if raw != saved:
                db.execute(
                    "UPDATE leads SET fields=? WHERE job_id=?", (saved, f.duplicate)
                )
                count += 1
    return count


def counts(db: sqlite3.Connection, history: Submissions) -> dict[str, int]:
    return dict(
        Counter(
            group
            for group, _ in selection(db, history)
            if group in {"Review", "Priority"}
        )
    )


def main() -> None:
    root = Path("private")
    settings = daily.load_settings(
        argparse.Namespace(
            **{key: root / f"{key}.toml" for key in ("profile", "search", "priority")}
        )
    )
    history = Submissions.load(root / "web/applications.sqlite3")
    with (
        closing(readonly(root / "job-scout.sqlite3")) as legacy,
        closing(readonly(root / "web/leads.sqlite3")) as source,
        closing(sqlite3.connect(":memory:")) as copy,
    ):
        source.backup(copy)
        findings = preview(copy, legacy, history, settings, checks(root))
        print("Current", counts(copy, history))
        for f in sorted(findings, key=lambda f: -f.duplicate):
            lead = json.loads(f.snapshots[1])
            print(
                f.duplicate,
                f.original,
                lead["Employer"],
                lead["Job title"],
                f.action,
                f.reason,
                sep=" | ",
            )
        print("Suppressed on copy", reconcile_copy(copy, findings))
        print("Projected", counts(copy, history))
        print("Repeat changes", reconcile_copy(copy, findings))


if __name__ == "__main__":
    main()
