"""Comparable measurements on current pilot and new observations."""

import random
import re
import statistics
from collections import Counter
from dataclasses import replace
from datetime import datetime
from typing import Any

from job_scout.appointments import appointment
from job_scout.daily import Settings
from job_scout.discovery import AREAS, tags
from job_scout.providers.common import date
from job_scout.screening import contract as is_contract

from .options import Access, options
from .sources import Listing

Row = dict[str, Any]


def advanced_role(title: str, body: str, threshold: int) -> bool:
    """Hold senior titles only with corroborating leadership or experience evidence."""
    if not re.search(
        r"\b(?:principal|director|manager|lead|staff)\b", title, re.IGNORECASE
    ):
        return False
    if re.search(
        r"\b(?:manage a team|supervise direct reports)\b", body, re.IGNORECASE
    ):
        return True
    degree = r"ph\.?d\.?"
    for m in re.finditer(
        r"\b(\d{1,2})\+?\s*(?:\(phd\) )?(?:years?|yrs?)\b", body, re.IGNORECASE
    ):
        before = body[max(0, m.start() - 35) : m.start()]
        after = body[m.end() : m.end() + 55]
        if int(m[1]) >= threshold and (
            re.search(
                degree + r"(?: with)?(?: typically)?[ (+:,]*$", before, re.IGNORECASE
            )
            or re.match(
                r"(?: of)? (?:relevant )?(?:professional|industry|commercial|with (?:a )?ph\.?d)",
                after,
                re.IGNORECASE,
            )
            or "(phd)" in m[0].lower()
        ):
            return True
    return False


def metrics(
    key: int,
    item: Listing,
    scoring: Row,
    settings: Settings,
    access: Access,
    now: datetime,
    original: str | None,
    confidence: str,
) -> Row:
    job = item.job
    evidence = tags(job)
    primary = min(
        evidence,
        key=lambda k: (not evidence[k].startswith("title:"), -len(evidence[k]), k),
        default="untagged",
    )
    geo = options(item, settings.policy, access)
    fit = scoring["fit"]["score"]
    priority = scoring["priority"]["value"]
    preference = appointment(job, settings.search)
    queue = "audit" if preference.action == "exclude" else scoring["queue"]
    if preference.action == "verify" and queue == "priority":
        queue = "review"
    published = date(original)
    fresh = bool(
        confidence == "high"
        and published
        and 0 <= (now - published).total_seconds() <= 7 * 86400
    )
    contract = is_contract(
        replace(job, employment_type=item.employment or job.employment_type)
    )
    if contract or geo["eligibility"] == "ineligible":
        queue = "audit"
    advanced = advanced_role(
        job.title, job.description or "", settings.policy.advanced_threshold
    )
    relevant = bool(
        queue in ("priority", "review")
        and fit is not None
        and fit >= settings.policy.relevant_score
    )
    actionable = bool(
        relevant
        and geo["best"]
        and geo["best"]["geo"] == "yes"
        and geo["eligibility"] != "ineligible"
        and not contract
        and not advanced
        and item.status in ("active", "recent")
        and not scoring.get("tracked")
    )
    return {
        "id": key,
        "screening_exclusions": [
            why
            for applies, why in (
                (contract, "Contract or temporary appointment"),
                (geo["eligibility"] == "ineligible", "Explicit authorization conflict"),
                (preference.action == "exclude", preference.reason),
            )
            if applies
        ],
        "appointment": preference.action,
        "appointment_reason": preference.reason,
        "company": job.company,
        "title": job.title,
        "location": job.location,
        "work": job.workplace_type,
        "employment": item.employment,
        "source_level": item.level,
        "req": job.requisition_id,
        "source_id": job.job_id,
        "updated": job.updated_at.isoformat() if job.updated_at else None,
        "source": job.source,
        "board": job.board_id,
        "areas": list(evidence),
        "primary": primary,
        "evidence": evidence,
        "fit": fit,
        "priority": priority,
        "queue": queue,
        "access": geo["eligibility"],
        "options": geo,
        "preferred": geo["factor"] == 1,
        "description": bool(job.description),
        "original": original,
        "confidence": confidence,
        "fresh": fresh,
        "availability": item.status,
        "strong": fit is not None and fit >= 80,
        "relevant": relevant,
        "actionable": actionable,
        "eligible": geo["eligibility"] == "eligible",
        "unverified": item.status != "active",
        "verified": item.status == "active",
        "unknown": geo["eligibility"] == "verify",
        "contract": contract,
        "advanced_requirement": advanced,
        "url": job.url,
        "production_authorization": scoring["priority"]["authorization"]["checks"],
        "production_geo": scoring["priority"]["geo"]["factor"],
        "stage": scoring["priority"]["level"]["state"],
    }


def counts(rows: list[Row]) -> Row:
    result: Row = {
        "n": len(rows),
        "employers": len({r["company"] for r in rows}),
        "sources": len({r["source"] for r in rows}),
    }
    for field in (
        "fresh",
        "strong",
        "relevant",
        "eligible",
        "unknown",
        "actionable",
        "verified",
        "unverified",
        "preferred",
        "description",
        "contract",
    ):
        result[field] = sum(bool(r[field]) for r in rows)
    result["strong_actionable"] = sum(r["strong"] and r["actionable"] for r in rows)
    result["dated"] = sum(
        r["confidence"] == "high" and bool(r["original"]) for r in rows
    )
    for metric in ("fit", "priority"):
        values = [r[metric] for r in rows if r[metric] is not None]
        result["mean_" + metric] = round(statistics.mean(values), 2) if values else None
    result["percentages"] = {
        name: round(100 * result[name] / len(rows), 2) if rows else None
        for name in (
            "relevant",
            "verified",
            "eligible",
            "actionable",
            "strong",
            "description",
            "dated",
            "fresh",
            "preferred",
        )
    }
    return result


def rank(rows: list[Row], method: str) -> list[Row]:
    pool = [r for r in rows if r["actionable"] and r["priority"] is not None]
    field = "fit" if method == "technical" else "priority"
    pool.sort(key=lambda r: (-r[field], r["id"]))
    if method != "diverse":
        return pool[:50]
    selected: list[Row] = []
    seen: Counter[str] = Counter()
    while pool and len(selected) < 50:

        def adjusted(r: Row) -> float:
            penalty = min(12, 3 * seen[r["primary"]])
            return (
                float(r["priority"]) - penalty
                if r["fit"] >= 70
                else float(r["priority"]) - 12
            )

        pick = max(pool, key=adjusted)
        pool.remove(pick)
        selected.append(pick)
        seen[pick["primary"]] += 1
    return selected


def summary(rows: list[Row]) -> Row:
    result = counts(rows)
    result["categories"] = {
        k: counts([r for r in rows if k in r["areas"]]) for k in AREAS
    }
    result["providers"] = {
        k: counts([r for r in rows if k == r["source"]])
        for k in sorted({r["source"] for r in rows})
    }
    for field in (
        "primary",
        "company",
        "location",
        "board",
        "work",
        "employment",
        "confidence",
        "queue",
        "access",
        "availability",
        "original",
        "fit",
        "priority",
    ):
        result[field + "_distribution"] = dict(
            Counter(
                str(r[field]) if r[field] not in (None, "") else "unknown" for r in rows
            )
        )
    for method in ("technical", "priority", "diverse"):
        ordered = rank(rows, method)
        result[method] = {}
        for n in (10, 20, 50):
            top = ordered[:n]
            result[method][str(n)] = {
                "ids": [r["id"] for r in top],
                "tags": Counter(k for r in top for k in r["areas"]),
                "primary": Counter(r["primary"] for r in top),
                "strong_nonquant": sum(
                    r["strong"]
                    and bool(r["areas"])
                    and "quantitative" not in r["areas"]
                    for r in top
                ),
            }
    return result


def sample(rows: list[Row]) -> list[int]:
    rng = random.Random(713)
    items = sorted(
        (
            r
            for r in rows
            if r["verified"]
            and r["description"]
            and r["access"] != "ineligible"
            and not r["contract"]
            and r.get("appointment") != "exclude"
        ),
        key=lambda r: r["id"],
    )
    rng.shuffle(items)
    chosen = []
    for low, high in ((80, 101), (50, 80), (0, 50)):
        for area in AREAS:
            pick = next(
                (
                    r
                    for r in items
                    if area in r["areas"]
                    and r["fit"] is not None
                    and low <= r["fit"] < high
                ),
                None,
            )
            if pick:
                chosen.append(pick["id"])
                items.remove(pick)
    rng.shuffle(chosen)
    return chosen
