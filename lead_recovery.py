"""Local source reconciliation and conservative screening of short alert cards."""

import json
import re
import sqlite3
from dataclasses import asdict, replace
from datetime import UTC, datetime
from typing import Any

from gmail_alerts import Alert
from gmail_discovery import reference
from job_scout.daily import Settings
from job_scout.discovery import NON_ROLE, broaden, tags
from job_scout.filtering import evaluate
from job_scout.models import JobPosting
from job_scout.posting_identity import urls
from job_scout.priority import geography, seniority
from job_scout.screening import restrictions
from lead_bank import HEADERS, Lead

DIRECT = {"greenhouse", "lever", "ashby", "smartrecruiters", "workable", "recruitee"}


def preliminary(card: Alert, settings: Settings) -> str | None:
    """Use real alert text for screening only. Never construct a fit score."""
    if not card.title or NON_ROLE.search(card.title):
        return None
    snippet = "\n".join(filter(None, (card.seniority, card.snippet)))
    job = JobPosting(
        card.platform,
        "",
        reference(card.url),
        card.employer,
        card.title,
        card.url,
        card.location or None,
        snippet or None,
    )
    search = settings.search
    decision = broaden(job, evaluate(job, search, borderline=True, actionable=True))
    if settings.access.opt and any(
        c.rule == "sponsorship" and c.status == "INELIGIBLE"
        for c in decision.eligibility.checks
    ):
        search = replace(
            search, constraints=replace(search.constraints, needs_sponsorship=False)
        )
        decision = broaden(job, evaluate(job, search, borderline=True, actionable=True))
    status, signals = restrictions(job, settings.access)
    geo = geography(job, settings.policy)
    level = seniority(job, settings.profile, settings.policy)
    if (
        decision.exclusions
        or status == "ineligible"
        or "no" in (geo.state, level.state)
        or not (decision.categories or tags(job))
    ):
        return None
    if (
        geo.state == "yes"
        and geo.factor >= 1
        and level.state == "yes"
        and not signals
        and not any("verify" in note.lower() for note in decision.notes)
        and not re.search(
            r"\b(?:senior|sr|lead|staff|principal|vp)\b", card.title, re.IGNORECASE
        )
    ):
        return "Priority"
    return "Review"


def partial_lead(card: Alert, key: int, group: str) -> Lead:
    return dict.fromkeys(HEADERS, "") | {
        "Job Scout ID": str(key),
        "First discovered": datetime.now(UTC).date().isoformat(),
        "Employer": card.employer,
        "Job title": card.title,
        "Location": card.location,
        "Application URL": card.url,
        "Lead status": "New",
        "Queue": group,
        "Application queue": "High priority"
        if group == "Priority"
        else "Worth reviewing",
        "Evaluation": "preliminary",
        "Eligibility": "UNKNOWN",
        "Source keys": json.dumps(sorted(urls(card.url) | {reference(card.url)})),
        "Qualification check": "Verify availability, qualifications and work authorization.",
        "Alert defaults": json.dumps(
            [card.employer, card.title, card.location, card.url]
        ),
    }


def sources(
    row: dict[str, Any], *, website: bool = False, cards: list[Alert] | None = None
) -> None:
    current = set(row.get("Discovery sources", "").split())
    if website:
        current.add("Website")
    if cards:
        prior = json.loads(row.get("Gmail alerts") or "[]")
        merged = {(a["message"], a["url"]): a for a in prior}
        for card in cards:
            merged.setdefault((card.message, card.url), asdict(card))
        row["Gmail alerts"] = json.dumps(list(merged.values()))
    if row.get("Gmail alerts"):
        current.add("Email")
    elif row.get("Source") in DIRECT and row.get("Source job ID"):
        current.add("Website")
    if current:
        row["Discovery sources"] = " ".join(
            x for x in ("Website", "Email") if x in current
        )


def identities(row: dict[str, Any]) -> set[str]:
    return urls(row.get("Application URL") or "") | set(
        json.loads(row.get("Source keys") or "[]")
    )


def reconcile(
    db: sqlite3.Connection,
    legacy: dict[int, str],
    web: set[str],
    mail: dict[str, list[Alert]],
) -> None:
    """Lazy JSON migration inside the discovery transaction, including archived records."""
    for key, raw in db.execute("SELECT job_id,fields FROM leads"):
        row = json.loads(raw)
        keys = identities(row)
        website = bool(keys & web) or bool(legacy.get(key) and legacy[key] in keys)
        cards = [card for k in sorted(keys & mail.keys()) for card in mail[k]]
        before = row.copy()
        sources(row, website=website, cards=cards)
        if row != before:
            db.execute(
                "UPDATE leads SET fields=? WHERE job_id=?",
                (json.dumps(row, sort_keys=True), key),
            )


def upgrade(old: dict[str, Any], full: Lead) -> None:
    """Change model fields in place. User edits and original identity always win."""
    oldkeys = identities(old)
    original = json.loads(old.get("Alert defaults", "[]"))
    for field, value in zip(
        ("Employer", "Job title", "Location", "Application URL"), original
    ):
        if old.get(field) == value and full.get(field):
            old[field] = full[field]
    for field in (
        "Technical fit",
        "Fit version",
        "Application priority",
        "Queue",
        "Application queue",
        "Web settings",
        "Original description",
        "Description SHA-256",
        "Source",
        "Source board ID",
        "Source job ID",
        "Source requisition ID",
        "Retrieved UTC",
        "Neural shadow",
        "Eligibility",
    ):
        if field in full:
            old[field] = full[field]
    old["Source keys"] = json.dumps(sorted(oldkeys | identities(full)))
    old["Evaluation"] = "full"
    if (
        old.get("Qualification check")
        == "Verify availability, qualifications and work authorization."
    ):
        old["Qualification check"] = ""
