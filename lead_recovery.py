"""Local source reconciliation and conservative screening of short alert cards."""

import json
import re
import sqlite3
from dataclasses import asdict, replace
from datetime import UTC, datetime
from typing import Any

from gmail_alerts import PARSER, Alert, combine, valid_title
from gmail_discovery import Batch, reference
from job_scout.daily import Settings
from job_scout.discovery import NON_ROLE, broaden, tags
from job_scout.filtering import Decision, evaluate
from job_scout.models import JobPosting
from job_scout.posting_identity import role, urls
from job_scout.priority import Signal, geography, seniority
from job_scout.screening import restrictions
from lead_bank import HEADERS, Lead, Submissions, lead_group

DIRECT = {"greenhouse", "lever", "ashby", "smartrecruiters", "workable", "recruitee"}


def preliminary_inputs(
    card: Alert, settings: Settings
) -> tuple[JobPosting, Decision, str, dict[str, str], Signal, Signal]:
    """Collect the existing screen signals without applying queue policy."""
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
    return job, decision, status, signals, geo, level


def preliminary(card: Alert, settings: Settings) -> str | None:
    """Use real alert text for screening only. Never construct a fit score."""
    if not valid_title(card.title) or card.conflict or NON_ROLE.search(card.title):
        return None
    job, decision, status, signals, geo, level = preliminary_inputs(card, settings)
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
            identity = (card.message, card.url)
            if card.indeed_version > merged.get(identity, {}).get("indeed_version", 0):
                merged[identity] = asdict(card)
            else:
                merged.setdefault(identity, asdict(card))
        row["Gmail alerts"] = json.dumps(list(merged.values()))
    if row.get("Gmail alerts"):
        current.add("Email")
    elif (
        not row.get("Enrichment confidence")
        and row.get("Source") in DIRECT
        and row.get("Source job ID")
    ):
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


def indeed_candidate(
    row: Lead, batch: Batch, history: Submissions, settings: Settings
) -> Lead:
    """Preview only undisputed metadata fills for same-run employer matching.

    The write transaction rechecks the stored lead before applying any plan.
    """
    if row.get("Evaluation") != "preliminary":
        return row
    url = row.get("Application URL", "")
    ref = reference(url)
    cards = batch.links.get(ref, [])
    if not any(c.indeed_version for c in cards):
        return row
    defaults = json.loads(row.get("Alert defaults") or "[]")
    if defaults != [row["Employer"], row["Job title"], row["Location"], url]:
        return row
    card = combine(cards)
    if (
        ref in batch.conflicts
        or card.title != row["Job title"]
        or not card.employer
        or not card.location
        or row["Employer"] not in ("", card.employer)
        or row["Location"] not in ("", card.location)
        or history.matches(card.employer, card.title, identities(row))
        or not preliminary(card, settings)
    ):
        return {**row, "Evaluation": "withheld"}
    return {**row, "Employer": card.employer, "Location": card.location}


def repair(
    db: sqlite3.Connection,
    batch: Batch,
    history: Submissions,
    settings: Settings,
    *,
    indeed_only: bool = False,
) -> None:
    """Recheck exact URL matches only. Never transfer decisions to a changed identity."""
    fresh = {
        reference(c.url)
        for cards in batch.messages.values()
        for c in cards
        if c.parser == PARSER and bool(c.indeed_version) == indeed_only
    }
    if not fresh:
        return
    for key, raw, linked in db.execute(
        "SELECT job_id,fields,application_ref FROM leads"
    ):
        row = json.loads(raw)
        if (
            linked
            or row.get("Evaluation") != "preliminary"
            or lead_group(row) not in ("Review", "Priority")
        ):
            continue
        original = json.loads(row.get("Alert defaults") or "[]")
        if len(original) != 4 or row.get("Application URL") != original[3]:
            continue
        ref = reference(original[3])
        if ref not in fresh or batch.outcomes.get(ref) == f"preliminary {key}":
            continue
        card = combine(batch.links[ref])
        old_company, old_title, old_location, url = original
        if [row.get("Employer"), row.get("Job title")] != original[:2]:
            continue
        old = role(old_company, old_title)
        new = role(card.employer, card.title)
        # A legacy heading or a contradictory earlier registry observation may
        # explain a different identity. A changed label alone is insufficient.
        disputed = not valid_title(old_title)
        if db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='gmail_postings'"
        ).fetchone():
            prior = db.execute(
                "SELECT evidence FROM gmail_postings WHERE posting_key=?", (ref,)
            ).fetchone()
            if prior:
                for evidence in json.loads(prior[0]).values():
                    pair = role(evidence.get("employer", ""), evidence.get("title", ""))
                    if (
                        evidence.get("parser", 0) < PARSER
                        and pair
                        and old
                        and pair != old
                        and not valid_title(evidence.get("title", ""))
                    ):
                        disputed = True
        changed = bool(old and new and old != new)
        manual = (
            any(
                row.get(k)
                for k in (
                    "Fit rating",
                    "Feedback / Rejection Reason",
                    "Notes",
                    "Web queue",
                    "Suggested CV",
                )
            )
            or row.get("Qualification check")
            not in ("", "Verify availability, qualifications and work authorization.")
            or row.get("Lead status") != "New"
            or row.get("Location") != old_location
        )
        reason = ""
        if ref in batch.conflicts or card.conflict:
            reason = "Conflicting extraction evidence"
        elif not valid_title(card.title) or (disputed and not new):
            if not disputed:
                continue
            reason = "Held: insufficient identity evidence"
        elif changed and (manual or not disputed):
            reason = "Conflicting posting identity"
        elif not new and old and role(old_company, card.title) != old:
            reason = "Held: missing employer for changed title"
        elif (
            not old_company
            and role("company", old_title) != role("company", card.title)
            and (manual or not disputed)
        ):
            reason = "Conflicting posting identity"
        if reason:
            row["Alert hold"] = reason
            batch.outcomes[ref] = reason
            if reason.startswith("Conflicting"):
                batch.conflicts.add(ref)
        else:
            card = replace(
                card,
                employer=card.employer or old_company,
                location=card.location or ("" if changed else old_location),
            )
            if row.get("Location") != old_location:
                card = replace(card, location=row["Location"])
            updated = [card.employer, card.title, card.location, url]
            if (
                updated == original
                and not disputed
                and not row.get("Alert hold")
                and not history.matches(card.employer, card.title, identities(row))
            ):
                continue
            if history.matches(card.employer, card.title, identities(row)):
                batch.outcomes[ref] = "application duplicate"
                group = None
            else:
                if card.indeed_version:
                    batch.screened.add(ref)
                batch.preliminary += 1
                group = preliminary(card, settings)
                batch.outcomes[ref] = (
                    f"preliminary {key}"
                    if group
                    else "excluded by preliminary screening"
                )
            if updated != original:
                previous = json.loads(row.get("Previous alert defaults") or "[]")
                row["Previous alert defaults"] = json.dumps([*previous, original])
                row["Alert defaults"] = json.dumps(updated)
                row.update(
                    dict(
                        zip(
                            ("Employer", "Job title", "Location"),
                            updated[:3],
                            strict=True,
                        )
                    )
                )
            row.pop("Alert hold", None)
            if group and not row.get("Web queue"):
                defaults = partial_lead(card, key, group)
                for field in ("Queue", "Application queue"):
                    row[field] = defaults[field]
            elif (
                not group
                and batch.outcomes[ref].startswith("excluded")
                and not row.get("Web queue")
            ):
                row["Alert hold"] = batch.outcomes[ref]
        if row != json.loads(raw):
            db.execute(
                "UPDATE leads SET fields=? WHERE job_id=?",
                (json.dumps(row, sort_keys=True), key),
            )
