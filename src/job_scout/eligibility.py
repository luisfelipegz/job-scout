"""Conservative evidence checks for manual review, never legal determinations."""

import re
from dataclasses import dataclass
from enum import StrEnum

from job_scout.classification import match
from job_scout.models import JobPosting
from job_scout.preferences import Constraints


class Status(StrEnum):
    ELIGIBLE = "ELIGIBLE"
    INELIGIBLE = "INELIGIBLE"
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True)
class Check:
    rule: str
    status: Status
    reason: str


@dataclass(frozen=True)
class Assessment:
    checks: tuple[Check, ...]

    @property
    def status(self) -> Status:
        if any(c.status == Status.INELIGIBLE for c in self.checks):
            return Status.INELIGIBLE
        if not self.checks or any(c.status == Status.UNKNOWN for c in self.checks):
            return Status.UNKNOWN
        return Status.ELIGIBLE


def _decision(rule: str, passes: bool | None, evidence: str) -> Check:
    if passes is None:
        return Check(rule, Status.UNKNOWN, evidence)
    return Check(rule, Status.ELIGIBLE if passes else Status.INELIGIBLE, evidence)


_SPONSOR_NO = (
    r"\b(?:no (?:visa |immigration )?sponsorship(?! (?:is )?(?:required|necessary|needed))|(?:visa |immigration )?sponsorship (?:is )?(?:not available|unavailable|not offered|not provided)|"
    r"(?:cannot|can't|unable to|not able to|will not|do not|does not|won't) (?:provide |offer )?(?:visa sponsorship|immigration sponsorship|sponsorship|sponsor\b)|"
    r"(?:must|are required to) [^.?!;]{0,85}without (?:the need for )?(?:visa |employer |immigration )?sponsorship)\b"
)
_SPONSOR_YES = (
    r"\b(?:we (?:do |will )?(?:offer|provide) (?:visa |immigration )?sponsorship|"
    r"(?:visa |immigration )?sponsorship (?:is )?(?:available|provided|offered)|we (?:can|will) sponsor (?:visas|work visas|candidates))\b"
)
_AUTH_REQUIRED = r"\b(?:(?:must|need to|required to) (?:already )?(?:be (?:legally )?authori[sz]ed to work|have (?:valid |existing )?work authori[sz]ation)|(?:existing |current )?work authori[sz]ation (?:is )?required)\b"
_AUTH_WAIVED = r"\b(?:no (?:prior |existing )?work authori[sz]ation (?:is )?required|(?:existing |prior )?work authori[sz]ation (?:is )?not required)\b"


def _policy(
    body: str, rule: str, positive: str, negative: str, meets_requirement: bool = False
) -> Check:
    yes = re.search(positive, body)
    # A waiver such as "no work authorization required" contains the
    # positive requirement verbatim. Remove that span before testing conflicts.
    no = (
        re.search(negative, re.sub(positive, " ", body))
        if rule == "work authorization"
        else re.search(negative, body)
    )
    if yes and no:
        return _decision(rule, None, "conflicting posting statements")
    evidence = yes or no
    if not evidence:
        return _decision(rule, None, "no explicit policy identified")
    start, end = evidence.span()
    if rule == "sponsorship" and re.match(
        r"\s*(?:is )?(?:required|needed|necessary|assistance|support|guaranteed|guarantee)\b",
        body[end:],
    ):
        return _decision(rule, None, "ambiguous sponsorship wording")
    context = (
        re.split(r"[.!?;]", body[:start])[-1] + " " + re.split(r"[.!?;]", body[end:])[0]
    )
    if re.search(
        r"\b(?:may|might|only|unless|if|except|depending|case.by.case|not|limited|some|certain|eligible|select)\b",
        context,
    ) or body[end:].lstrip().startswith("?"):
        return _decision(rule, None, "conditional or ambiguous wording")
    return _decision(
        rule, bool(yes) or meets_requirement, f'posting: "{evidence.group()}"'
    )


def _experience(body: str, years: int) -> Check:
    minimums = set()
    pattern = r"\b(?P<prefix>at least |minimum of |minimum |requires? |required:? )?(?P<n>\d{1,2})(?P<plus>\+)? years?(?: of)? (?:relevant |professional |industry |work )?experience\b"
    for found in re.finditer(pattern, body):
        before = body[max(0, found.start() - 40) : found.start()]
        after = body[found.end() : found.end() + 55]
        if re.search(
            r"(?:preferred|bonus|ideally|nice to have|optional|\bor\b|\d\s*[-–])[^.;]*$",
            before,
        ) or re.search(
            r"^[^.;]*(?:preferred|optional|\bor\b|bonus|nice to have)", after
        ):
            continue
        if found["prefix"] or found["plus"] or re.match(r" (?:is )?required", after):
            minimums.add(int(found["n"]))
    if len(minimums) != 1:
        return _decision("experience", None, "missing, optional or multiple minima")
    minimum = minimums.pop()
    return _decision(
        "experience", years >= minimum, f"posting minimum: {minimum} years"
    )


_LEVELS = {
    "intern": ("intern", "internship"),
    "junior": ("junior", "jr", "entry level", "new grad"),
    "mid": ("mid level", "intermediate"),
    "senior": ("senior", "sr"),
    "lead": ("lead",),
    "staff": ("staff",),
    "principal": ("principal",),
    "manager": ("manager",),
    "director": ("director",),
}


def assess(job: JobPosting, rules: Constraints) -> Assessment:
    body = (job.description or "").lower().replace("’", "'")
    checks = []
    if rules.needs_sponsorship:
        checks.append(_policy(body, "sponsorship", _SPONSOR_YES, _SPONSOR_NO))
    if rules.has_work_authorization is not None:
        checks.append(
            _policy(
                body,
                "work authorization",
                _AUTH_WAIVED,
                _AUTH_REQUIRED,
                rules.has_work_authorization,
            )
        )
        # General work authorization does not establish citizenship or clearance.
        if re.search(
            r"\b(?:citizens? only|must be (?:an? )?(?:[a-z.]+ )?citizen|citizenship (?:is )?required|active security clearance required)\b",
            body,
        ):
            checks.append(
                _decision(
                    "additional authorization",
                    None,
                    "citizenship or clearance language needs review",
                )
            )
    if rules.seniority:
        levels = [level for level, names in _LEVELS.items() if match(job.title, names)]
        if len(levels) == 1:
            checks.append(
                _decision(
                    "seniority",
                    levels[0] in rules.seniority,
                    f"title heuristic: {levels[0]}",
                )
            )
        else:
            checks.append(
                _decision("seniority", None, "title level missing or ambiguous")
            )
    if rules.experience_years is not None:
        checks.append(_experience(body, rules.experience_years))
    if rules.workplaces:
        mode = job.workplace_type
        stated = [
            label
            for label in ("hybrid", "remote", "on-site")
            if match(job.location or "", (label,))
        ]
        source = "provider"
        if len(stated) > 1 or (mode and stated and mode not in stated):
            mode = None
            source = "conflicting workplace labels"
        elif not mode and stated:
            mode = stated[0]
            source = "location label heuristic"
        checks.append(
            _decision(
                "workplace",
                mode in rules.workplaces if mode else None,
                f"{source}: {mode}"
                if mode
                else source
                if source != "provider"
                else "unspecified",
            )
        )
    if rules.locations:
        checks.append(_location(job, rules.locations))
    for index, phrase in enumerate(rules.required_phrases, 1):
        present = match(body, (phrase,))
        checks.append(
            _decision(
                f"required phrase {index}",
                True if present else None,
                "literal phrase present" if present else "no evidence",
            )
        )
    return Assessment(tuple(checks))


def _location(job: JobPosting, locations: tuple[str, ...]) -> Check:
    """A broad remote label does not settle a specific residence restriction."""
    location = job.location or ""
    allowed = match(location, locations)
    broad = (
        "remote",
        "multiple",
        "various",
        "anywhere",
        "worldwide",
        "flexible",
        "united states",
        "usa",
        "us",
        "emea",
        "global",
        "unspecified",
    )
    uncertain = not location or match(location, broad) or job.workplace_type == "remote"
    restrictions = re.findall(
        r"\bmust (?:currently )?(?:be (?:based|located)|live|reside) in ([^.;!?\n]{1,80})(?=[.;!?\n]|$)",
        job.description or "",
        re.IGNORECASE,
    )
    if restrictions:
        if len(restrictions) > 1:
            return _decision("location", None, "multiple residence statements")
        required = restrictions[0]
        fits = match(required, locations)
        if (allowed and not fits) or (fits and not allowed and not uncertain):
            return _decision(
                "location", None, "location field and restriction disagree"
            )
        if match(required, ("or", "within", "except", "unless")) or (
            not fits and match(required, broad)
        ):
            return _decision("location", None, "ambiguous residence restriction")
        return _decision(
            "location", bool(fits), f"posting residence phrase: {required}"
        )
    passes = True if allowed else None if uncertain else False
    return _decision(
        "location",
        passes,
        f"location field: {location or 'missing'} (phrase heuristic)",
    )
