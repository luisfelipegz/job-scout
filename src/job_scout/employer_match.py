"""Offline vacancy identity evidence. No retrieval, scoring or updates."""

import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from urllib.parse import urlsplit

from job_scout.locations import _options
from job_scout.posting_identity import role, urlkey


class Confidence(StrEnum):
    CONFIRMED = "Confirmed match"
    STRONG = "Strong candidate"
    AMBIGUOUS = "Ambiguous match"
    NONE = "No match"


@dataclass(frozen=True)
class Vacancy:
    company: str
    title: str
    location: str = ""
    url: str = ""
    provider: str = ""
    board: str = ""
    external: str = ""
    # Only supply independently verified, employer-scoped requisitions.
    requisition: str = ""
    employment: str = ""
    degree: str = ""
    published: str = ""
    employer_id: str = ""


@dataclass(frozen=True)
class Posting:
    ref: str
    job: Vacancy
    # Caller must verify the employer board and original vacancy URL separately.
    registered: bool = False
    official_url: bool = False
    description: bool = False
    observed: str = ""
    stale: bool = False
    archived: bool = False
    applied: bool = False
    manual: bool = False
    automatic: bool = False
    sufficient: bool = False


@dataclass(frozen=True)
class Evidence:
    posting: Posting
    support: tuple[str, ...]
    conflicts: tuple[str, ...]
    missing: tuple[str, ...]
    independent: bool
    strong: bool


@dataclass(frozen=True)
class Result:
    classification: Confidence
    candidates: tuple[Evidence, ...]
    reason: str

    @property
    def archived(self) -> bool:
        return any(e.posting.archived for e in self.candidates)

    @property
    def applied(self) -> bool:
        return any(e.posting.applied for e in self.candidates)


def _places(text: str) -> set[str]:
    places = set()
    for value in _options(text):
        city = value.casefold().strip()
        if city in {"unknown", "n/a", "unspecified", "remote", "usa", "united states"}:
            continue
        city = re.sub(r"^(?:nyc|new york city)(?=,|$)", "new york", city)
        if city:
            places.add(city)
    return places


def _compatible(a: str, b: str) -> bool:
    return a == b or a.startswith(b + ", ") or b.startswith(a + ", ")


def _degree(title: str) -> str:
    if re.search(r"\bph\.?d\b", title, re.IGNORECASE):
        return "phd"
    if re.search(r"\bmaster(?:['’]?s)?\b", title, re.IGNORECASE):
        return "master"
    return ""


def _valid(value: str) -> bool:
    return value.strip().casefold() not in {
        "",
        "-",
        "0",
        "unknown",
        "none",
        "n/a",
        "tbd",
        "unspecified",
    }


def _official(url: str) -> bool:
    part = urlsplit(url)
    host = (part.hostname or "").lower().rstrip(".")
    return bool(
        part.scheme == "https"
        and host
        and part.path.strip("/")
        and not re.search(r"(^|\.)(linkedin\.com|lnkd\.in)$", host)
    )


def compare(query: Vacancy, posting: Posting) -> Evidence | None:
    job = posting.job
    q, j = role(query.company, query.title), role(job.company, job.title)
    if (
        not q
        or not j
        or not all(map(_valid, (query.company, job.company, query.title, job.title)))
    ):
        return None
    same_owner = bool(query.employer_id and query.employer_id == job.employer_id)
    if not same_owner and q[0] != j[0]:
        return None
    support = ["registry employer" if same_owner else "normalized employer"]
    conflicts: list[str] = []
    missing: list[str] = []
    if query.employer_id and job.employer_id and not same_owner:
        conflicts.append("different registry employers")
    if not posting.registered:
        missing.append("verified employer board")
    ids = []
    if (
        posting.official_url
        and _official(job.url)
        and urlkey(query.url) == urlkey(job.url)
    ):
        ids.append("official posting URL")
    same_board = (
        (query.provider, query.board) == (job.provider, job.board)
        and _valid(job.provider)
        and _valid(job.board)
    )
    if (
        same_board
        and job.provider.casefold() not in {"linkedin", "email", "gmail"}
        and _valid(query.external)
        and _valid(job.external)
    ):
        if query.external == job.external:
            ids.append("board-scoped ATS ID")
        else:
            conflicts.append("different ATS IDs")
    if _valid(query.requisition) and _valid(job.requisition):
        if query.requisition == job.requisition:
            ids.append("verified requisition")
        else:
            conflicts.append("different requisitions")
    exact = q[1] == j[1]
    # Graduate directories sometimes separate degree from title and omit year.
    degree = query.degree or _degree(query.title)
    other = job.degree or _degree(job.title)
    graduate = bool(
        degree
        and job.degree
        and q[1].startswith(j[1] + " ")
        and re.fullmatch(r"(?:master s|masters|phd)(?: 20\d\d)?", q[1][len(j[1]) + 1 :])
    )
    if not exact and not ids and not graduate:
        return None
    if exact:
        support.append("exact normalized title")
    elif graduate:
        support.append("directory base title")
        missing.append("full graduate title/year")
    else:
        conflicts.append("title or qualification differs")
    for field, a, b in (
        ("degree", degree, other),
        ("employment type", query.employment, job.employment),
    ):
        if a and b:
            (support if a.casefold() == b.casefold() else conflicts).append(field)
        elif a or b:
            missing.append(field)
    left, right = _places(query.location), _places(job.location)
    compatible = any(_compatible(a, b) for a in left for b in right)
    if not left or not right:
        missing.append("location")
    elif compatible:
        support.append("compatible location")
    else:
        conflicts.append("location mismatch")
    if query.published and job.published:
        (support if query.published[:10] == job.published[:10] else conflicts).append(
            "publication date"
        )
    else:
        missing.append("publication comparison")
    independent = bool(ids and posting.registered)
    support.extend(ids)
    if not independent:
        missing.append("independent official vacancy identity")
    if not posting.description:
        missing.append("description")
    return Evidence(
        posting,
        tuple(support),
        tuple(conflicts),
        tuple(missing),
        independent,
        posting.registered and exact and compatible and posting.description,
    )


def match(
    query: Vacancy, postings: Iterable[Posting], *, fresh_since: date | None = None
) -> Result:
    """Assess identity separately from action blockers. No assumed cache lifetime."""
    candidates = tuple(
        sorted(
            (e for p in postings if (e := compare(query, p))),
            key=lambda e: e.posting.ref,
        )
    )
    if not candidates:
        reason = (
            "missing employer"
            if not _valid(query.company)
            else "no corresponding posting"
        )
        return Result(Confidence.NONE, (), reason)
    if len(candidates) > 1:
        return Result(Confidence.AMBIGUOUS, candidates, "multiple possible vacancies")
    e = candidates[0]
    if e.conflicts:
        return Result(Confidence.AMBIGUOUS, candidates, "contradictory evidence")
    if not e.independent:
        return Result(
            Confidence.STRONG if e.strong else Confidence.AMBIGUOUS,
            candidates,
            "no verified vacancy link",
        )
    p = e.posting
    blockers = []
    if p.archived or p.applied:
        blockers.append("protected history")
    if not p.description:
        blockers.append("description unavailable")
    if p.stale or (
        fresh_since and p.observed and p.observed[:10] < fresh_since.isoformat()
    ):
        blockers.append("stale description")
    elif not p.observed or fresh_since is None:
        blockers.append("freshness unverified")
    if "location" in e.missing or "full graduate title/year" in e.missing:
        blockers.append("incomplete vacancy details")
    return Result(
        Confidence.CONFIRMED,
        candidates,
        ", ".join(blockers) or "verified identity and current description",
    )
