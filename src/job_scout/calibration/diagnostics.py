"""Read-only explanations anchored to the review day."""

import json
import re
import sqlite3
from dataclasses import asdict
from datetime import UTC, datetime
from typing import Any

from job_scout import discovery, freshness
from job_scout.daily import Settings
from job_scout.eligibility import Status
from job_scout.providers.common import date
from job_scout.views import Opportunity

AS_OF = datetime(2026, 12, 14, 23, 59, 59, tzinfo=UTC)
CUES = {
    "specialization": r"molecular simulation|quantum algorithms|guidance, navigation|interop layers|compiler|low.latency|production software|electrical characterization|probe station|radiation effects|wafer|device reliability",
    "work": r"predictive models|calibrating|statistical methods|research|simulation|experimentation|production|modeling|data analysis",
    "qualifications": r"ph\.?d|must have|experience (?:in|with)|required|preferred",
    "stage": r"years? (?:of |industry )?experience|graduate|postdoc|management|leadership",
    "restrictions": r"visa|sponsor|work authori|citizenship|clearance|contractor|permanent resident",
}


def excerpts(body: str) -> dict[str, list[str]]:
    return {
        kind: list(
            dict.fromkeys(
                body[max(0, m.start() - 65) : m.end() + 110]
                for m in re.finditer(pattern, body, re.IGNORECASE)
            )
        )[:6]
        for kind, pattern in CUES.items()
    }


def explain(
    db: sqlite3.Connection, key: int, row: Opportunity, settings: Settings
) -> dict[str, Any]:
    stored = db.execute(
        """SELECT j.queue,j.application,p.*,
    EXISTS(SELECT 1 FROM job_links WHERE first_id=j.id OR second_id=j.id) linked
    FROM jobs j LEFT JOIN publication p ON j.id=p.job WHERE j.id=?""",
        (key,),
    ).fetchone()
    applied = stored["application"] != "none" or any(
        str(key) in json.loads(s[0]).get("links", {})
        for s in db.execute("SELECT state FROM sheet_sync")
    )
    recent = freshness.assess(stored, AS_OF, settings.timing)
    original = date(stored["original"])
    p = row.priority
    policy = settings.policy
    auth = {
        Status.ELIGIBLE: 1.0,
        Status.UNKNOWN: policy.unknown_authorization,
        Status.INELIGIBLE: policy.ineligible,
    }[p.authorization.status]
    critical = any(
        g.startswith("critical:") for g in row.fit.components["experience"].unknown
    )
    profile = settings.profile
    terms = (
        set(profile.skills)
        | set(profile.experience)
        | set(profile.qualifications)
        | set(profile.responsibilities)
        | set(profile.categories)
    )
    matches = [m for part in row.fit.components.values() for m in part.matches]
    body = (row.job.description or "").strip()
    return {
        "description": "stored normalized text"
        if body
        else "unknown — missing description, title signals only",
        "posting_excerpts": excerpts(body),
        "location": row.job.location,
        "profile_evidence": {
            t: profile.skills.get(t, "listed")
            for t in sorted(terms & {m.split(" (")[0] for m in matches})
        },
        "partial": [m for m in matches if "transferable" in m],
        "areas": discovery.tags(row.job),
        "decision": asdict(row.decision),
        "fit": asdict(row.fit),
        "priority": asdict(p),
        "authorization": p.authorization.status.value,
        "authorization_factor": auth,
        "critical_factor": 0.25 if critical else 1.0,
        "queue": row.queue,
        "reason": row.reason,
        "stored_queue": stored["queue"],
        "application_flag": applied,
        "duplicate_link": bool(stored["linked"]),
        "freshness": asdict(recent),
        "publication": {
            f: stored[f]
            for f in (
                "original",
                "confidence",
                "provenance",
                "modified",
                "last_published",
            )
        },
        "verify_age": bool(original and (AS_OF - original).days >= 365),
    }
