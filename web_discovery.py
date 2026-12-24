"""On-demand live search worker. Run with the Legacy environment, never its daily writer."""

import argparse
import fcntl
import hashlib
import json
import sqlite3
from collections import Counter
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

import web_shadow
from application_bank import DATABASE
from job_scout import daily, storage
from job_scout.config import Company, load_companies
from job_scout.models import JobPosting
from job_scout.retrieval import retrieve
from job_scout.sheets.plan import urls
from job_scout.sheets.reconcile import name
from job_scout.views import Opportunity
from lead_bank import HEADERS, LEADS, Lead, queues, ranking_key

# Allow only these previously verified, non-focused public feeds from the user's config.
BOARDS = (
    ("greenhouse", "drweng"),
    ("greenhouse", "queracomputinginc"),
    ("lever", "quantco-"),
    ("lever", "atomcomputing"),
    ("greenhouse", "lilasciences"),
    ("ashby", "periodic-labs"),
)


def readonly(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)


def identities(
    source: str, board: str, external: str, employer: str, title: str, req: str | None
) -> set[str]:
    keys = {json.dumps([source, board, external])}
    if req and valid_requisition(req):
        keys.add(json.dumps([*name(employer, title), req.strip()]))
    return keys


def valid_requisition(req: str | None) -> bool:
    return req is not None and req.strip().casefold() not in {
        "",
        "unknown",
        "n/a",
        "none",
        "tbd",
        "-",
        "0",
    }


def posting_keys(job: JobPosting) -> set[str]:
    return identities(
        job.source, job.board_id, job.job_id, job.company, job.title, job.requisition_id
    ) | {storage.canonical(job.url)}


def legacy_index(db: sqlite3.Connection) -> set[str]:
    known = set()
    for source, board, external, url, company, title, req in db.execute("""
        SELECT source,board,external_id,canonical,json_extract(posting,'$.company'),
        json_extract(posting,'$.title'),json_extract(posting,'$.requisition_id') FROM jobs"""):
        known.add(url)
        known.update(identities(source, board, external, company, title, req))
    return known


def new_lead(
    row: Opportunity, key: int, signature: str, retrieved_at: datetime
) -> Lead:
    job = row.job
    if not job.description or not job.description.strip():
        raise ValueError("Cannot persist a lead without its description")
    return dict.fromkeys(HEADERS, "") | {
        "Job Scout ID": str(key),
        "First discovered": datetime.now(UTC).date().isoformat(),
        "Employer": job.company,
        "Job title": job.title,
        "Location": job.location or "",
        "Application URL": job.url,
        "Fit version": row.fit.version,
        "Technical fit": str(row.fit.score),
        "Application priority": str(row.priority.value),
        "Queue": row.queue.capitalize(),
        "Application queue": "High priority"
        if row.queue == "priority"
        else "Worth reviewing",
        "Lead status": "New",
        "Web settings": signature,
        "Original description": job.description,
        "Description SHA-256": hashlib.sha256(
            job.description.encode("utf-8")
        ).hexdigest(),
        "Source": job.source,
        "Source board ID": job.board_id,
        "Source job ID": job.job_id,
        "Source requisition ID": job.requisition_id or "",
        "Retrieved UTC": retrieved_at.isoformat(),
        "Source keys": json.dumps(sorted(posting_keys(job))),
    }


def lead_index(db: sqlite3.Connection, known: set[str]) -> int:
    key = 0
    for existing, raw in db.execute("SELECT job_id,fields FROM leads"):
        key = min(existing, key)
        fields = json.loads(raw)
        known.update(urls(fields.get("Application URL") or ""))
        known.update(json.loads(fields.get("Source keys", "[]")))
    return key


def existing_input(db: sqlite3.Connection, lead: Lead) -> dict[str, object] | None:
    """Require the same posting and comparable saved fit, or leave its slot alone."""
    try:
        key = int(lead["Job Scout ID"])
        fit = float(lead["Technical fit"])
        if key < 0:
            body = lead["Original description"]
            if (
                lead.get("Fit version") != "fit-v3"
                or hashlib.sha256(body.encode()).hexdigest()
                != lead["Description SHA-256"]
            ):
                return None
        else:
            row = db.execute(
                "SELECT posting,assessment FROM jobs WHERE id=?", (key,)
            ).fetchone()
            if not row:
                return None
            job = json.loads(row[0])
            stored = json.loads(row[1])["fit"]
            if (
                stored["version"] != "fit-v3"
                or stored["score"] != fit
                or job["company"] != lead["Employer"]
                or job["title"] != lead["Job title"]
                or storage.canonical(job["url"]) not in urls(lead["Application URL"])
            ):
                return None
            body = job["description"]
        if body and 0 <= fit <= 100:
            return {"description": body, "fit": fit, "version": "fit-v3"}
    except (ValueError, KeyError, TypeError, sqlite3.Error):
        return None
    return None


def discover(
    legacy: Path,
    applications: Path,
    leads: Path,
    companies: list[Company],
    settings: daily.Settings,
) -> dict[str, int | list[str]]:
    # A process-scoped advisory lock is released even if the UI times out.
    with leads.with_suffix(".discovery.lock").open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {"busy": 1}
        return _discover(legacy, applications, leads, companies, settings)


def _discover(
    legacy: Path,
    applications: Path,
    leads: Path,
    companies: list[Company],
    settings: daily.Settings,
) -> dict[str, int | list[str]]:
    errors: list[str] = []
    configured = {(c.provider, c.board_id): c for c in companies if not c.focused}
    with closing(readonly(legacy)) as db:
        allowed = set(
            db.execute(
                "SELECT source,board FROM sources WHERE status='active' AND mechanism='public_board' AND access='public' AND restrictions=''"
            )
        )
        selected = []
        for board_key in BOARDS:
            if board_key in allowed and board_key in configured:
                selected.append(configured[board_key])
            else:
                errors.append(f"{board_key[1]} unavailable or restricted")
        known = legacy_index(db)
        active = queues(leads.resolve())
        previous = active["Priority"] + active["Review"]
        eligible = [
            (ranking_key(r), post)
            for r in previous
            if (post := existing_input(db, r)) is not None
        ]
    with closing(readonly(applications)) as apps:
        applied = set()
        for employer, title, links in apps.execute(
            "SELECT company,position,job_url FROM applications"
        ):
            if not urls(links):
                applied.add(name(employer, title))
            known.update(urls(links))
    with closing(readonly(leads)) as local:
        lead_index(local, known)
    examined = skipped = 0
    candidates: list[tuple[Opportunity, datetime]] = []
    # Fetch before taking a write lock. Never evaluate cached Legacy postings.
    for company, feed in retrieve(selected):
        retrieved_at = datetime.now(UTC)
        counts: Counter[str] = Counter()
        jobs, warning, info = daily.scan(company, feed, counts)
        examined += feed.received_count
        skipped += counts["duplicate rows"]
        if warning:
            errors.append(f"{company.name}: {info[0]} feed ({info[2]} invalid)")
        for job in jobs:
            keys = posting_keys(job)
            if keys & known or (
                name(job.company, job.title) in applied
                and not valid_requisition(job.requisition_id)
            ):
                skipped += 1
                continue
            if not job.description or not job.description.strip():
                errors.append(f"{company.name}: missing description")
                continue
            result = settings.assess(job)
            if (
                result.queue in ("priority", "review")
                and result.fit.score is not None
                and result.priority.value is not None
            ):
                candidates.append((result, retrieved_at))
    # Classifications are final before optional inference. Never hold a lock on SQLite while scoring.
    shadows = web_shadow.batch(
        legacy,
        [
            {
                "description": row.job.description,
                "fit": row.fit.score,
                "version": row.fit.version,
            }
            for row, _ in candidates
        ]
        + [post for _, post in eligible],
    )
    scores: dict[str, float] = {}
    for (identity, _), raw in zip(eligible, shadows[len(candidates) :], strict=True):
        if (value := web_shadow.ordering_score(raw)) is not None:
            scores[identity] = value
    existing_scored = len(scores)
    additions: Counter[str] = Counter()
    with (
        closing(
            sqlite3.connect(leads.resolve().as_uri() + "?mode=rw", uri=True, timeout=5)
        ) as db,
        db,
    ):
        db.execute("BEGIN IMMEDIATE")
        key = lead_index(db, known)
        for (row, retrieved_at), shadow in zip(
            candidates, shadows[: len(candidates)], strict=True
        ):
            keys = posting_keys(row.job)
            if keys & known:
                skipped += 1
                continue
            # Negative local IDs cannot collide with positive Legacy posting IDs.
            key -= 1
            lead = new_lead(row, key, settings.signature, retrieved_at)
            lead["Neural shadow"] = shadow
            if (value := web_shadow.ordering_score(shadow)) is not None:
                scores[ranking_key(lead)] = value
                additions["neural"] += 1
            else:
                additions["fallbacks"] += 1
            db.execute(
                "INSERT INTO leads(job_id,fields) VALUES (?,?)",
                (key, json.dumps(lead, sort_keys=True)),
            )
            known.update(keys)
            additions[row.queue] += 1
        # Rebuild only the derived display order, never the lead records.
        db.execute(
            "CREATE TABLE IF NOT EXISTS web_order(identity TEXT PRIMARY KEY,hybrid REAL NOT NULL)"
        )
        cached = dict(db.execute("SELECT identity,hybrid FROM web_order"))
        if cached != scores:
            db.execute("DELETE FROM web_order")
            db.executemany("INSERT INTO web_order VALUES (?,?)", scores.items())
    return {
        "examined": examined,
        "neural": additions["neural"],
        "fallbacks": additions["fallbacks"],
        "existing_scored": existing_scored,
        "existing_fallbacks": len(previous) - existing_scored,
        "priority": additions["priority"],
        "review": additions["review"],
        "known": skipped,
        "errors": errors,
    }


if __name__ == "__main__":
    private = Path("private")
    config = load_companies(private / "config.toml")
    profile = daily.load_settings(
        argparse.Namespace(
            profile=private / "profile.toml",
            search=private / "search.toml",
            priority=private / "priority.toml",
        )
    )
    print(json.dumps(discover(storage.DATABASE, DATABASE, LEADS, config, profile)))
