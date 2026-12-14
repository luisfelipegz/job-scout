"""Appointment preference shared by retrieval, cached recommendations and review."""

import re
from dataclasses import dataclass
from typing import Literal

from job_scout.models import JobPosting
from job_scout.preferences import Search

POST = r"\bpost[\s‐‑–-]?doc(?:toral|torate)?\b"
OFFER = re.compile(
    rf"(?:\b(?:this|the) (?:position|role|appointment|fellowship) (?:is|will be) (?:an? )?|"
    rf"\b(?:seeking|hiring|recruiting|looking for|join us as|appointed as|work as) (?:an? )?(?:(?:highly|motivated|talented|new|full-time|hands-on|outstanding) ){{0,2}}|"
    rf"\bapplications (?:are )?(?:invited|open) for (?:an? )?|\bthis is (?:an? )?){POST}(?! (?:experience|training|background|affairs|office|program manager))|"
    rf"{POST} (?:appointment|fellowship|position) (?:is available|will be|is open)|"
    rf"\b(?:appointment type|position type|job classification|title):\s*{POST}|"
    rf"\b(?:you will (?:serve|join) as|hired as|classified as|offering) (?:an? )?{POST}|"
    rf"\bas (?:an? )?{POST} (?:fellow|researcher|associate),? you",
    re.IGNORECASE,
)
VERIFY = "Verify appointment"


@dataclass(frozen=True)
class Appointment:
    action: Literal["allow", "verify", "exclude"] = "allow"
    reason: str = ""


def appointment(job: JobPosting, search: Search) -> Appointment:
    if not search.exclude_institutional_postdocs:
        return Appointment()
    name = job.company.strip().lower()
    if name in search.industry_employers:
        sector = "industry"
    elif name in search.national_labs or re.search(
        r"\bnational (?:lab(?:oratory|oratories)?|accelerator laboratory)\b", name
    ):
        sector = "national laboratory"
    elif name in search.academic_employers or re.search(
        r"\b(?:university|college|academic institution)\b", name
    ):
        sector = "academic"
    elif re.search(r"\b(?:inc|llc|corp|corporation|ltd|pharmaceuticals)\.?$", name):
        sector = "industry"
    else:
        sector = "unknown"
    title = job.title
    body = job.description or ""
    offered = bool(OFFER.search(body))
    if re.search(r"\bnon[- ]?post[- ]?doc", title, re.IGNORECASE) and not offered:
        return Appointment()
    titled = bool(re.search(POST, title, re.IGNORECASE)) and not re.search(
        rf"{POST} (?:affairs|office|program manager|experience)|\bintern(?:ship)?\b|\bnon[- ]?{POST}",
        title,
        re.IGNORECASE,
    )
    conflict = bool(
        re.search(
            r"\b(?:permanent|tenure[- ]track|staff scientist|staff research|non[- ]?post[- ]?doc(?:toral)?)\b",
            title,
            re.IGNORECASE,
        )
        or re.search(
            r"\b(?:this (?:role|position|appointment) is (?:permanent|(?:a )?staff|not (?:a )?post[- ]?doc)|not a post[- ]?doctoral appointment)",
            body,
            re.IGNORECASE,
        )
    )
    if titled and re.search(
        r"\b(?:intern|student|phd)\s*(?:or|/|and)\s*post[- ]?doc", title, re.IGNORECASE
    ):
        conflict = True
    if (titled or offered) and re.search(
        r"\bindustr(?:y|ial) post[- ]?doc", title, re.IGNORECASE
    ):
        if sector == "unknown":
            sector = "industry"
        elif sector != "industry":
            return Appointment("verify", VERIFY + " — conflicting employer context")
    if (titled or offered) and conflict:
        return Appointment(
            "verify", VERIFY + " — conflicting postdoc and staff evidence"
        )
    if not (titled or offered):
        if re.search(
            r"\b(?:research fellow(?:ship)?|fellowship|^fellow$)\b",
            title,
            re.IGNORECASE,
        ) and not re.search(
            r"\b(?:phd|doctoral student|undergraduate|graduate student|pre[- ]?doctoral)\b",
            title,
            re.IGNORECASE,
        ):
            return Appointment("verify", VERIFY + " — fellowship type unspecified")
        return Appointment()
    evidence = "title" if titled else "description"
    if sector == "unknown":
        return Appointment("verify", VERIFY + " — postdoc employer type unknown")
    reason = f"{sector} postdoc identified in {evidence}"
    return Appointment("allow" if sector == "industry" else "exclude", reason)
