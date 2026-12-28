"""Pure Strategy E routing for alert evidence. No persistence or publication."""

import re
from dataclasses import dataclass, replace
from enum import StrEnum

from gmail_alerts import Alert, valid_title
from job_scout.appointments import appointment
from job_scout.classification import match
from job_scout.daily import Settings
from job_scout.discovery import NON_ROLE, tags
from job_scout.filtering import Decision
from job_scout.priority import Signal
from lead_recovery import preliminary, preliminary_inputs


class Route(StrEnum):
    CONTINUE = "continue"
    HOLD = "evidence_required"
    EXCLUDE = "excluded"


class Protection(StrEnum):
    APPLICATION = "application"
    ARCHIVE = "manual_archive"
    DUPLICATE = "duplicate"
    GRADUATION = "confirmed_graduation_mismatch"
    ENROLLMENT = "confirmed_enrollment_mismatch"


class Gate(StrEnum):
    INVALID = "invalid_title"
    CONFLICT = "conflict"
    NON_ROLE = "non_role"
    CATEGORY = "category"
    INTERNSHIP = "internship"
    TITLE = "excluded_title"
    STUDENT = "enrollment"
    CONTRACT = "contract"
    APPOINTMENT = "institutional_postdoc"
    ELIGIBILITY = "hard_constraint"
    ACCESS = "authorization"
    FOREIGN = "international_preference"
    LOCATION = "location_restriction"
    LEVEL = "seniority"
    OTHER = "other_filter"


@dataclass(frozen=True)
class Result:
    key: str
    provider: str
    route: Route
    group: str | None
    protections: tuple[Protection, ...]
    gates: tuple[Gate, ...]
    screening: Decision
    technical: tuple[tuple[str, str], ...]
    geography: Signal
    seniority: Signal
    authorization: str
    restrictions: tuple[tuple[str, str], ...]
    missing: tuple[str, ...]
    title_filters: tuple[str, ...]
    investigation_match: str | None
    version: str = "strategy-e-1"

    @property
    def first(self) -> Protection | Gate | None:
        if self.protections:
            return self.protections[0]
        return self.gates[0] if self.gates else None

    @property
    def reconsiderable(self) -> tuple[Gate, ...]:
        """Only these individual gates may be reconsidered for evidence."""
        return tuple(g for g in self.gates if g in SOFT)

    @property
    def hard(self) -> tuple[Protection | Gate, ...]:
        confirmed = tuple(
            p
            for p in self.protections
            if p in (Protection.GRADUATION, Protection.ENROLLMENT)
        )
        return confirmed + tuple(
            g
            for g in self.gates
            if g in {Gate.ELIGIBILITY, Gate.ACCESS, Gate.STUDENT, Gate.LEVEL}
        )


# Frozen extensions of the configured category rules. Keep the offline reference independent.
BROAD = {
    "research_engineering": (
        "research staff",
        "research, audio",
        "research scientist",
        "industrial scientist",
        "physics research",
        "semiconductor research",
        "researcher",
        "associate, research",
    ),
    "machine_learning": ("ai/ml developer",),
    "quantitative_research": (
        "systematic portfolio strategy",
        "data strategist",
        "quant risk analyst",
        "systematic research",
        "quantitative finance",
        "quant/systematic",
        "fundamental research analyst",
    ),
}
NARROW = {
    "research_engineering": ("applied researcher",),
    "quantitative_research": (
        "quant risk researcher",
        "phd program - quantitative finance",
    ),
}
QUANT = re.compile(
    r"\b(?:quant(?:itative)? (?:risk |finance )?(?:research\w*|analyst|trader|developer)|systematic (?:research\w*|trading)|quantitative finance)\b",
    re.IGNORECASE,
)
TECH = re.compile(
    r"\b(?:industrial scientist|scientific (?:research\w*|computing)|research (?:analyst|engineer|scientist)|data (?:engineering|analytics developer|strategy)|graduate (?:trader|trading)|automation engineer)\b",
    re.IGNORECASE,
)

EXTRA = (
    "data strategy & sourcing",
    "floor trader",
    "quantitive analyst",
    "data engineer",
)
SOFT = {Gate.CATEGORY, Gate.FOREIGN, Gate.INTERNSHIP}


def _family(card: Alert, settings: Settings, gates: tuple[Gate, ...]) -> str | None:
    if not gates or set(gates) - SOFT:
        return None
    title = card.title
    if gates == (Gate.CATEGORY,) and not match(
        title, ("principal", "lead", "product experience")
    ):
        if extra := match(title, EXTRA):
            return extra
        synonyms = dict(settings.search.synonyms)
        for mapping in (NARROW, BROAD):
            for category, phrases in mapping.items():
                synonyms[category] = synonyms.get(category, ()) + phrases
        expanded = replace(settings, search=replace(settings.search, synonyms=synonyms))
        if preliminary(card, expanded):
            return match(
                title,
                tuple(
                    p
                    for m in (NARROW, BROAD)
                    for phrases in m.values()
                    for p in phrases
                ),
            )
    if re.search(
        r"\b(?:principal|lead|director|manager|clinical|equity research|postdoc\w*)\b",
        title,
        re.IGNORECASE,
    ):
        return None
    hit = QUANT.search(title) or TECH.search(title)
    return hit.group() if hit else None


def decide(
    card: Alert, settings: Settings, *, protections: tuple[Protection, ...] = ()
) -> Result:
    """Caller supplies ordered protections and verified incompatibilities. No route establishes qualification."""
    job, screen, status, signals, geo, level = preliminary_inputs(card, settings)
    evidence = tags(job)
    title = card.title
    filters = tuple(p for p in settings.search.exclude_titles if match(title, (p,)))
    gates: list[Gate] = []
    if not valid_title(title):
        gates.append(Gate.INVALID)
    if card.conflict:
        gates.append(Gate.CONFLICT)
    if NON_ROLE.search(title):
        gates.append(Gate.NON_ROLE)
    # Filtering exposes ordered string exclusions. Map exact constants only;
    # unknown or newly added exclusions cannot become investigation overrides.
    codes = {
        "no target category matched": Gate.CATEGORY,
        "excluded title phrase matched": Gate.INTERNSHIP
        if filters and all(p in {"intern", "internship"} for p in filters)
        else Gate.TITLE,
        "student role or explicit enrollment requirement": Gate.STUDENT,
        "Contractor or temporary contract appointment": Gate.CONTRACT,
        "hard constraint failed": Gate.ELIGIBILITY,
    }
    rule = appointment(job, settings.search)
    if rule.action == "exclude":
        codes[rule.reason] = Gate.APPOINTMENT
    gates.extend(codes.get(x, Gate.OTHER) for x in screen.exclusions)
    if status == "ineligible":
        gates.append(Gate.ACCESS)
    if geo.state == "no":
        gates.append(
            Gate.FOREIGN if geo.reason == "Non-US work location" else Gate.LOCATION
        )
    if level.state == "no":
        gates.append(Gate.LEVEL)
    if not (screen.categories or evidence) and Gate.CATEGORY not in gates:
        gates.append(Gate.CATEGORY)
    group = None
    family = None
    route = Route.EXCLUDE
    if not protections:
        if not gates:
            group = preliminary(card, settings)
            if group:
                route = Route.CONTINUE
        else:
            family = _family(card, settings, tuple(gates))
            if family:
                route = Route.HOLD
    missing = tuple(
        k
        for k in ("employer", "location", "snippet", "employment_type")
        if not getattr(card, k).strip()
    )
    return Result(
        job.job_id,
        card.platform,
        route,
        group,
        protections,
        tuple(gates),
        screen,
        tuple(evidence.items()),
        geo,
        level,
        status,
        tuple(signals.items()),
        missing,
        filters,
        family,
    )
