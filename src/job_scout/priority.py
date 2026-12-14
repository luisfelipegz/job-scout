"""Soft US and career-stage preferences, independent of technical relevance."""

import re
import tomllib
from dataclasses import dataclass
from pathlib import Path

from job_scout.eligibility import Assessment, Status, assess
from job_scout.locations import Geography, location_tier, parse_geography
from job_scout.models import JobPosting
from job_scout.preferences import Constraints
from job_scout.profile import Profile
from job_scout.ranking import Fit


@dataclass(frozen=True)
class Policy:
    international: float = 0.10
    unclear_location: float = 0.40
    excessive: float = 0.15
    unclear_seniority: float = 0.70
    unknown_authorization: float = 0.85
    ineligible: float = 0
    relevant_score: float = 45
    minimum_priority: float = 25
    industry_threshold: int = 3
    leadership_threshold: int = 1
    advanced_threshold: int = 6
    research_years: int | None = None
    strong_score: float = 70
    graduation_year: int | None = None
    geography: Geography | None = None


def load_policy(path: Path) -> Policy:
    try:
        with path.open("rb") as stream:
            data = tomllib.load(stream)
    except (OSError, ValueError):
        raise ValueError("Cannot read priority TOML.") from None
    if (
        set(data) - {"priority", "geography"}
        or "priority" not in data
        or not isinstance(data["priority"], dict)
    ):
        raise ValueError("Expected [priority].")
    for key, value in data["priority"].items():
        if key == "geography" or key not in Policy.__dataclass_fields__:
            raise ValueError("Unknown priority option.")
        if key == "graduation_year":
            if type(value) is not int or not 1900 <= value <= 2100:
                raise ValueError("Expected a four-digit graduation year.")
        elif key.endswith(("_threshold", "_years")):
            if type(value) is not int or value < 0:
                raise ValueError("Expected nonnegative integer years.")
        elif type(value) not in (float, int) or not 0 <= value <= (
            100 if key in ("relevant_score", "minimum_priority", "strong_score") else 1
        ):
            raise ValueError("Invalid priority threshold or multiplier.")
    return Policy(
        **data["priority"],
        geography=parse_geography(data) if "geography" in data else None,
    )


def local_policy(explicit: Path | None, profile: Path | None) -> Policy:
    if explicit:
        return load_policy(explicit)
    if profile and profile.parent.resolve() == Path("private").resolve():
        path = profile.with_name("priority.toml")
        if path.is_file():
            return load_policy(path)
    return Policy()


@dataclass(frozen=True)
class Signal:
    state: str
    factor: float
    reason: str


_US = r"\b(?:united states(?: of america)?|u\.?s\.?(?:a\.?)?|new york|chicago|san francisco|boston|seattle|austin|los angeles|washington dc)\b"
_STATE = r",\s*(?:AL|AK|AZ|AR|CA|CO|CT|DE|DC|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|MD|MA|MI|MN|MS|MO|MT|NE|NV|NH|NJ|NM|NY|NC|ND|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VT|VA|WA|WV|WI|WY)\b"
_ABROAD = r"\b(?:canada|toronto|ontario|montreal|ottawa|vancouver|uk|united kingdom|england|london|oxford|germany|berlin|munich|france|paris|zurich|switzerland|spain|barcelona|japan|tokyo|singapore|israel|tel aviv|india|australia|netherlands|ireland|mexico|eu|europe|emea|apac|brazil|china|italy|sweden|south korea|poland|austria|belgium|denmark|finland|portugal|new zealand)\b"
_COUNTRY = r"\b(?:united states|u\.?s\.?(?:a\.?)?)\b"


def geography(job: JobPosting, p: Policy) -> Signal:
    if p.geography is not None:
        tier, factor, reason = location_tier(job, p.geography)
        if tier == "foreign":
            return Signal("no", p.international, reason)
        return Signal(tier, p.unclear_location if tier == "review" else factor, reason)
    loc = job.location or ""
    states = "Alabama|Alaska|Arizona|Arkansas|California|Colorado|Connecticut|Delaware|Florida|Hawaii|Idaho|Illinois|Indiana|Iowa|Kansas|Kentucky|Louisiana|Maine|Maryland|Massachusetts|Michigan|Minnesota|Mississippi|Missouri|Montana|Nebraska|Nevada|New Hampshire|New Jersey|New Mexico|North Carolina|North Dakota|Ohio|Oklahoma|Oregon|Pennsylvania|Rhode Island|South Carolina|South Dakota|Tennessee|Texas|Utah|Vermont|Virginia|Washington State|Wisconsin|Wyoming"
    if re.search(r"\b(?:" + states + r")\b", loc, re.IGNORECASE):
        loc += " USA"
    text = job.description or ""
    if re.search(r"\bremote\b", job.title, re.IGNORECASE):
        loc += " " + job.title[job.title.lower().index("remote") :]
    remote = bool(
        re.search(
            r"\bremote\b",
            loc + " " + (job.workplace_type or "") + " " + job.title,
            re.IGNORECASE,
        )
    )
    # Restrict body matches to work-location language. A US office or visa reference is insufficient.
    text = re.sub(r"\bU\.S\.?", "USA", text)
    # Company addresses and authorization boilerplate do not grant remote access.
    text = re.sub(
        r"\b(?:authorized|eligible|authorization|right|permission|legally able) to work (?:in|from) (?:the )?"
        + _COUNTRY,
        "",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(
        r"\b(?:we are|company is|team is|headquarters (?:is|are)|offices? (?:is|are)) (?:based|located) in (?:the )?"
        + _COUNTRY,
        "",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(
        r"\b(?:cannot|may not|must not) work outside (?:of )?(?:the )?" + _COUNTRY,
        "must work in USA",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(
        r"\b(?:remote|work remotely) from anywhere (?:in|within) ",
        "remote in ",
        text,
        flags=re.IGNORECASE,
    )
    rules = re.findall(
        r"\b(?:remote(?:ly)?(?: work)? (?:in|from|within|across|only in)|(?:work|working|reside|live|based|located|residing) (?:in|from|within)|open to (?:candidates in )?|location:)\s*(?:the )?([^.;!\n]{1,65})",
        text,
        re.IGNORECASE,
    )
    if remote:
        rules.extend(
            re.findall(
                r"\b(?:remote[- :,(]+|must be in (?:the )?|must be (?:based |located )?in (?:the )?)([^.;!\n]{1,55})",
                text,
                re.IGNORECASE,
            )
        )
    allowed = any(
        re.match(_COUNTRY, x, re.IGNORECASE)
        and not re.search(r"time ?zones?|hours", x, re.IGNORECASE)
        for x in rules
    )
    foreign = any(re.match(_ABROAD, x, re.IGNORECASE) for x in rules)
    denied = bool(
        re.search(
            r"\b(?:(?:work(?:ing)? |based |located |resid(?:e|ing) |candidates? )outside (?:of )?|excluding |except |not (?:available |permitted )?(?:in |from )?|cannot work from )(?:the )?"
            + _COUNTRY,
            loc + " " + text,
            re.IGNORECASE,
        )
    )
    if re.search(
        r"\b(?:non[- ]us|no us applicants|us applicants (?:are )?not (?:eligible|permitted)|us excluded)\b",
        loc + " " + text,
        re.IGNORECASE,
    ):
        denied = True
    us = bool(re.search(_US, loc, re.IGNORECASE) or re.search(_STATE, loc))
    abroad = bool(re.search(_ABROAD, loc, re.IGNORECASE))
    unclear = Signal(
        "review",
        p.unclear_location,
        "missing, ambiguous or conflicting US location evidence",
    )
    if remote and re.search(
        r"\b(?:canada|uk|eu|europe|emea|india|germany|australia)[- ]only\b",
        text,
        re.IGNORECASE,
    ):
        foreign = True
    if re.search(
        r"\b(?:outside (?:of )?|except )(?:the )?" + _COUNTRY, loc, re.IGNORECASE
    ) or re.search(
        r"outside (?:of )?(?:the )?" + _COUNTRY + r"\s+only", text, re.IGNORECASE
    ):
        denied = True
    if denied:
        return Signal("no", p.international, "US work explicitly excluded")
    if (
        (foreign and allowed)
        or (foreign and not allowed and us)
        or (allowed and abroad and not us)
    ):
        return unclear
    if (
        remote
        and re.search(
            r"\b(?:us|usa|united states)[- ](?:time ?zones?|hours)\b",
            loc,
            re.IGNORECASE,
        )
        and not allowed
    ):
        return unclear
    if (
        remote
        and re.search(
            r"\b(?:us|united states) (?:office|headquarters)\b", loc, re.IGNORECASE
        )
        and not allowed
    ):
        return unclear
    if us or allowed:
        if remote and not (
            allowed or re.search(_COUNTRY, loc, re.IGNORECASE) or re.search(_STATE, loc)
        ):
            return unclear
        return Signal("yes", 1, "US work location listed")
    if abroad or foreign:
        return Signal("no", p.international, "non-US location listed")
    return unclear


_YEARS = re.compile(
    r"\b(\d{1,2})(?:\s*[-–]\s*\d+)?\+?\s*(?:years?|yrs?)\b", re.IGNORECASE
)
_INDUSTRY = r"\b(?:industry|commercial|professional|post[- ]?(?:degree|phd|doctoral)|after (?:the |your )?phd|following (?:the |your )?phd)\b"
_LEAD = r"\b(?:manage|managing|lead|leading|supervise|supervising|hire and manage) (?:and (?:mentor|grow) )?(?:(?:a|an|the|our|multiple|engineering|technical|research|cross-functional|large|software|data science|ml|of|\d+) ){0,5}(?:teams?|engineers|scientists|researchers|direct reports)\b|\b(?:people management|direct reports|technical leadership|own the technical roadmap|set technical direction)\b"


def seniority(job: JobPosting, profile: Profile, p: Policy) -> Signal:
    body = re.sub(
        r"ph\.d\.?", "phd", job.description or "", flags=re.IGNORECASE
    ).lower()
    for index, word in enumerate(
        [
            "zero",
            "one",
            "two",
            "three",
            "four",
            "five",
            "six",
            "seven",
            "eight",
            "nine",
            "ten",
        ]
    ):
        body = re.sub(r"\b" + word + r"(?= years?\b)", str(index), body)
    title = job.title.lower()
    senior = re.search(
        r"\b(?:lead|staff|principal|manager|director|head|senior|sr|vp)\b", title
    )
    phd = "phd" in profile.qualifications
    unclear = Signal(
        "review", p.unclear_seniority, "experience or responsibility level needs review"
    )
    positive = Signal("yes", 1, "graduate or early-career pathway")
    if re.search(
        r"current (?:university |college )?student graduating|must (?:currently )?be enrolled",
        body,
    ):
        return Signal(
            "review", p.unclear_seniority, "verify student status or graduation window"
        )
    ambiguous = False
    qualified = False
    for clause in re.split(r"[.;!?\n]", body):
        if (
            re.search(
                r"\b(?:preferred|optional|bonus|nice to have|not required|no management)\b",
                clause[:140],
            )
            and len(clause) < 150
        ):
            continue
        if re.search(_LEAD, clause) and not re.search(
            r"no direct reports|will not manage|without (?:any )?direct reports", clause
        ):
            return Signal(
                "no",
                p.excessive,
                "team management or technical leadership responsibility",
            )
        if phd and re.search(
            r"\b(?:phd|doctoral|graduate) (?:research|work|experience|studies|training).{0,35}(?:counts|qualifies|accepted|considered|satisfies|included)|(?:including|includes|accepts) (?:phd|doctoral) research|phd with (?:no|0)\b",
            clause,
        ):
            qualified = True
        for found in _YEARS.finditer(clause):
            tail = clause[found.end() : found.end() + 110]
            if re.search(
                r"^(?: of)?[^,]{0,42}\b(?:preferred|optional|not required)\b", tail
            ):
                continue
            window = clause[max(0, found.start() - 40) : found.end() + 85]
            if re.match(r" (?:ago|of company history|in business)", tail):
                continue
            if not re.search(
                r"experien|research|industry|professional|post[- ]?phd|management|leadership|working|building|developing",
                window,
            ):
                continue
            years = int(found[1])
            if phd and re.search(
                r"^.{0,30}experience,? or (?:a )?phd\b(?! with| plus)", tail
            ):
                qualified = True
                continue
            if (
                re.search(r"management|leadership|managing|leading", window)
                and years >= p.leadership_threshold
            ):
                return Signal("no", p.excessive, f"{years}+ years of leadership")
            if (
                senior
                and years >= p.advanced_threshold
                and re.search(
                    r"total experience|experience (?:building|managing|leading|delivering)",
                    tail,
                )
            ):
                return Signal(
                    "no", p.excessive, f"{years}+ years and advanced responsibilities"
                )
            if "track record of profitable" in tail and years >= p.industry_threshold:
                return Signal(
                    "no",
                    p.excessive,
                    f"{years}+ years and demonstrated profitable results",
                )
            if re.search(_INDUSTRY, window):
                if years >= p.industry_threshold:
                    return Signal(
                        "no",
                        p.excessive,
                        f"{years}+ years of professional or post-degree experience",
                    )
                ambiguous |= years > 0
            elif years == 0 or (
                "research" in window
                and p.research_years is not None
                and years <= p.research_years
            ):
                qualified = True
            else:
                ambiguous = True
    if ambiguous:
        return unclear
    if qualified:
        return Signal("yes", 1, "doctoral or research pathway identified")
    if senior:
        return unclear
    if re.search(
        r"\b(?:graduate|entry[- ]level|early[- ]career|junior|new grad)\b",
        title + " " + body,
    ):
        return positive
    if (
        phd
        and re.search(
            r"research scientist|applied scientist|quantitative researcher|research engineer",
            title,
        )
        and "phd" in body
    ):
        return Signal("yes", 1, "research role with doctoral pathway")
    return unclear


@dataclass(frozen=True)
class Priority:
    geo: Signal
    level: Signal
    authorization: Assessment
    value: float | None

    def unsuitable(self, policy: Policy) -> bool:
        return (
            self.authorization.status == Status.INELIGIBLE
            or self.value is None
            or self.value < policy.minimum_priority
        )


def prioritize(
    job: JobPosting, fit: Fit, profile: Profile, rules: Constraints, policy: Policy
) -> Priority:
    geo = geography(job, policy)
    level = seniority(job, profile, policy)
    auth = assess(
        job,
        Constraints(
            needs_sponsorship=rules.needs_sponsorship,
            has_work_authorization=rules.has_work_authorization,
        ),
    )
    factor = {
        Status.UNKNOWN: policy.unknown_authorization,
        Status.INELIGIBLE: policy.ineligible,
        Status.ELIGIBLE: 1.0,
    }[auth.status]
    return Priority(
        geo,
        level,
        auth,
        None
        if fit.score is None
        else round(fit.score * geo.factor * level.factor * factor, 2),
    )
