"""Crosswalk to local job IDs. Negative IDs belong only to the pilot."""

import hashlib
import json
import sqlite3
from dataclasses import asdict

from job_scout.calibration.dataset import normalized
from job_scout.storage import canonical

from .sources import Listing


def identify(
    db: sqlite3.Connection,
    item: Listing,
    day: str,
    stamp: str,
    existing: int | None = None,
) -> tuple[int, list[int]]:
    job = item.job
    company, title = normalized(job.company), normalized(job.title)
    req = job.requisition_id if item.original else None
    url = canonical(item.original or job.url)
    body = (
        hashlib.sha256(
            " ".join(job.description.casefold().split()).encode()
        ).hexdigest()
        if job.description
        else None
    )
    source = (job.source, job.board_id, job.job_id)
    prior = {
        r[0]
        for r in db.execute(
            "SELECT job FROM observations WHERE source=? AND board=? AND external=?",
            source,
        )
    }
    possible = []
    matches = []
    for key, other, old_req, link, digest in db.execute(
        "SELECT id,title,req,original,body FROM identities WHERE employer=?", (company,)
    ):
        same_url = link == url
        same_req = bool(req and old_req == req)
        if other != title:
            if same_url or same_req:
                possible.append(key)
            continue
        if req and old_req and req != old_req:
            continue
        if (key in prior or same_url or same_req) and (
            not body or not digest or digest == body or key in prior
        ):
            matches.append(key)
        else:
            possible.append(key)
    if existing is not None:
        key = existing
    elif len(matches) == 1:
        key = matches[0]
    else:
        possible.extend(matches)
        key = db.execute(
            "SELECT min(coalesce(min(id),0),0)-1 FROM identities"
        ).fetchone()[0]
    db.execute(
        "INSERT OR IGNORE INTO identities VALUES(?,?,?,?,?,?)",
        (key, company, title, req, url, body),
    )
    db.execute(
        "INSERT OR IGNORE INTO observations VALUES(?,?,?,?,?,?,?)",
        (day, *source, key, json.dumps(asdict(item), default=str), stamp),
    )
    return key, sorted(set(possible) - {key})


def merge(first: Listing, second: Listing) -> Listing:
    from dataclasses import replace

    if second.status == "active" and first.status != "active":
        first, second = second, first
    offices: dict[str, set[str]] = {}
    for item in (first, second):
        if first.original and not item.original:
            continue
        for i, loc in enumerate(item.offices or (item.job.location or "",)):
            offices.setdefault(loc, set()).add(
                item.restrictions[i] if i < len(item.restrictions) else ""
            )
    return replace(
        first,
        offices=tuple(offices),
        restrictions=tuple(" ".join(sorted(s)) for s in offices.values()),
    )
