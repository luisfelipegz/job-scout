"""Shared authorization evidence and pilot location checks. No legal determination."""

import re
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from job_scout.locations import _options, _state
from job_scout.priority import Policy, geography

if TYPE_CHECKING:
    from .sources import Listing


@dataclass(frozen=True)
class Access:
    citizen: bool | None = None
    resident: bool | None = None
    opt: bool | None = None
    stem_approved: bool | None = None
    clearance: bool | None = None


US = r"(?:u\.?s\.?a?\.?|united states)"
CUES = {
    "citizen": rf"{US} citizens? only|{US} citizenship (?:is )?required|(?:requires?|must have) {US} citizenship|must be (?:a )?{US} citizen|only {US} citizens",
    "resident": rf"(?:{US} )?permanent residents? only|(?:{US} )?permanent residency (?:is )?required|must be (?:a )?{US} permanent resident",
    "either": rf"{US} citizens?(?:ship)? or (?:lawful )?(?:{US} )?permanent residents?",
    "clearance": r"active (?:security |secret |top secret )?clearance (?:is )?required|(?:must (?:have|hold)|requires?) (?:an )?active [\w() -]{0,60}clearance",
    "export": r"\bitar\b|export[- ]control|u\.?s\.? persons?\b",
    "opt": r"(?:accepts?|welcome|open to|supports?) (?:candidates (?:on|with) )?(?:f-?1 )?opt\b|(?<!stem )\bopt (?:is )?(?:accepted|welcome)",
    "no_opt": r"\bno (?:f-?1 )?opt\b|(?:do|does|will) not accept (?:f-?1 )?opt|opt (?:is )?not accepted",
    "stem": r"stem[- ]opt",
    "training": r"e-?verify|i-?983",
    "sponsor": r"h-?1b sponsorship (?:is )?(?:available|offered)|will sponsor",
    "no_sponsor": r"no (?:visa )?sponsorship|sponsorship (?:is )?(?:unavailable|not available)|(?:cannot|will not|unable to|do not) (?:provide )?(?:visa )?sponsor|without (?:the need for )?(?:visa )?sponsorship",
    "other": r"authorized to work|work authorization|generally prohibits citizens|security clearance|citizenship requirement|restricted countries",
}


def eligibility(body: str, access: Access) -> tuple[str, dict[str, str]]:
    if not re.search(
        r"citizen|resident|clearance|export|itar|persons?|opt\b|verify|983|sponsor|authoriz|restricted countries",
        body,
        re.IGNORECASE,
    ):
        return "verify", {}
    evidence = {}
    for key, pattern in CUES.items():
        for m in re.finditer(pattern, body, re.IGNORECASE):
            if re.search(
                r"\b(?:not|never|no|does not|do not|will not)\s*$",
                body[: m.start()],
                re.IGNORECASE,
            ):
                continue
            evidence[key] = body[max(0, m.start() - 32) : m.end() + 50]
            break
    if "citizen" in evidence and re.search(
        r"citizen(?:ship)?(?:,| or) (?:an? )?(?:lawful|legal|protected|green card|refugee|asylee|authorized)",
        evidence["citizen"],
        re.IGNORECASE,
    ):
        evidence["alternatives"] = "Verify alternative pathways"
        blocked = False
    elif "either" in evidence and not re.search(
        r"must|require|only|restricted|limited", evidence["either"], re.IGNORECASE
    ):
        blocked = False
    elif "either" in evidence and re.search(
        r"permanent residents? (?:or|and)|or protected|or (?:an? )?export",
        body,
        re.IGNORECASE,
    ):
        evidence["alternatives"] = "Verify alternative authorization pathways"
        blocked = False
    elif "either" in evidence:
        blocked = access.citizen is False and access.resident is False
    else:
        blocked = (
            "citizen" in evidence
            and access.citizen is False
            or "resident" in evidence
            and access.resident is False
        )
    if (
        blocked
        or ("clearance" in evidence and access.clearance is False)
        or ("no_opt" in evidence and access.opt and "opt" not in evidence)
    ):
        return "ineligible", evidence
    if (
        access.stem_approved
        and re.search(r"participates in e-?verify", body, re.IGNORECASE)
        and re.search(r"(?:supports?|provides?) (?:form )?i-?983", body, re.IGNORECASE)
        and "stem" in evidence
        and "training" in evidence
        and re.search(r"accepts? stem opt", body, re.IGNORECASE)
        and set(evidence) == {"stem", "training"}
    ):
        return "eligible", evidence
    if (
        access.opt
        and "opt" in evidence
        and set(evidence) <= {"opt", "sponsor", "training", "stem"}
    ):
        return "eligible", evidence
    return "verify", evidence


ALIASES = {
    "nyc": "New York City, NY",
    "chicagoland": "Chicago, IL",
    "bay area": "San Francisco, CA",
    "san francisco bay area": "San Francisco, CA",
    "greater los angeles": "Los Angeles, CA",
    "south florida": "Miami, FL",
}


def options(item: "Listing", policy: Policy, access: Access) -> dict[str, Any]:
    job = item.job
    places = []
    for i, office in enumerate(item.offices or (job.location or "",)):
        rule = item.restrictions[i] if i < len(item.restrictions) else ""
        status, evidence = eligibility(
            job.title + "\n" + (job.description or "") + "\n" + rule, access
        )
        clean = (
            re.sub(r",\s*(?:United States|USA|US)$", "", office, flags=re.IGNORECASE)
            if office.count(",") >= 2
            else office
        )
        parts = (
            [clean]
            if re.search(r"\bremote\b", clean, re.IGNORECASE)
            else _options(clean)
        )
        for raw in parts or [""]:
            loc = ALIASES.get(raw.casefold(), raw)
            signal = geography(replace(job, location=loc), policy)
            city, _, state = loc.partition(",")
            code = _state(state.strip())
            if policy.geography:
                for region, names in (
                    policy.geography.preferred | policy.geography.less_preferred
                ).items():
                    if not code and city.casefold() in names:
                        code = region
            places.append(
                {
                    "raw": raw,
                    "normalized": loc,
                    "city": city
                    if signal.state == "yes"
                    and not re.search(r"remote|united states|^us$", city, re.IGNORECASE)
                    else None,
                    "state": code,
                    "country": "US"
                    if signal.state == "yes"
                    else "non-US"
                    if signal.state == "no"
                    else None,
                    "workplace": job.workplace_type,
                    "geo": signal.state,
                    "factor": signal.factor,
                    "mapping": signal.reason,
                    "access": status,
                    "evidence": evidence,
                    "restriction": rule,
                }
            )
    possible = [p for p in places if p["access"] != "ineligible"]
    choices = [p for p in possible if p["geo"] == "yes"] or possible
    # A locally unresolved restriction must not override a confirmed alternative.
    confirmed = [p for p in choices if p["access"] == "eligible"]
    if confirmed:
        choices = confirmed
    best = max(
        choices,
        key=lambda p: (p["factor"], p["access"] == "eligible", p["normalized"]),
        default=None,
    )
    return {
        "locations": places,
        "best": best,
        "factor": best["factor"] if best else 0,
        "eligibility": best["access"] if best else "ineligible",
    }
