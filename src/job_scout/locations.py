"""Offline, evidence-based US location matching for configured metro policies."""

import re
from dataclasses import dataclass

from job_scout.models import JobPosting
from job_scout.preferences import read_table, terms

_STATES = dict(
    pair.split(":", 1)
    for pair in [
        "AL:Alabama",
        "AK:Alaska",
        "AZ:Arizona",
        "AR:Arkansas",
        "CA:California",
        "CO:Colorado",
        "CT:Connecticut",
        "DE:Delaware",
        "DC:District of Columbia",
        "FL:Florida",
        "GA:Georgia",
        "HI:Hawaii",
        "ID:Idaho",
        "IL:Illinois",
        "IN:Indiana",
        "IA:Iowa",
        "KS:Kansas",
        "KY:Kentucky",
        "LA:Louisiana",
        "ME:Maine",
        "MD:Maryland",
        "MA:Massachusetts",
        "MI:Michigan",
        "MN:Minnesota",
        "MS:Mississippi",
        "MO:Missouri",
        "MT:Montana",
        "NE:Nebraska",
        "NV:Nevada",
        "NH:New Hampshire",
        "NJ:New Jersey",
        "NM:New Mexico",
        "NY:New York",
        "NC:North Carolina",
        "ND:North Dakota",
        "OH:Ohio",
        "OK:Oklahoma",
        "OR:Oregon",
        "PA:Pennsylvania",
        "RI:Rhode Island",
        "SC:South Carolina",
        "SD:South Dakota",
        "TN:Tennessee",
        "TX:Texas",
        "UT:Utah",
        "VT:Vermont",
        "VA:Virginia",
        "WA:Washington",
        "WV:West Virginia",
        "WI:Wisconsin",
        "WY:Wyoming",
    ]
)
_NAMES = {name.lower(): code for code, name in _STATES.items()}
_COUNTRY = r"\b(?:united states(?: of america)?|u\.?s\.?(?:a\.?)?)\b"
_US_CITIES = re.compile(
    r"\b(?:boston|chicago|new york city|san francisco|houston|los angeles|seattle|denver|san diego|philadelphia|dallas|miami|austin|washington dc|atlanta|pittsburgh|raleigh|las vegas|portland oregon)\b",
    re.IGNORECASE,
)
_FOREIGN = re.compile(
    r"\b(?:costa rica|canada|toronto|montreal|ottawa|british columbia|ontario|uk|united kingdom|england|london|oxford|germany|berlin|munich|france|paris|zurich|switzerland|spain|barcelona|japan|tokyo|singapore|israel|tel aviv|jerusalem|haifa|india|hyderabad|bangalore|bengaluru|mumbai|delhi|pune|australia|sydney|netherlands|rijswijk|amsterdam|ireland|mexico city|eu|europe|european union|emea|apac|brazil|china|italy|sweden|south korea|seoul|poland|austria|belgium|denmark|copenhagen|finland|portugal|new zealand|hong kong|taiwan|taipei|ukraine|argentina|dubai|united arab emirates|ipoh|malaysia|thailand|iceland|yerevan|international|aarhus|espoo|hsin-chu|lviv|karlsruhe|mannheim|krakow|kraków|tbilisi|bermuda|colombia|vancouver bc)\b",
    re.IGNORECASE,
)
_SPLIT = re.compile(r"\s*(?:[;|/&]|\bor\b(?=\s+\w{2,})|\band\b)\s*", re.IGNORECASE)


@dataclass(frozen=True)
class Geography:
    preferred: dict[str, tuple[str, ...]]
    less_preferred: dict[str, tuple[str, ...]]
    preferred_factor: float
    other_factor: float
    less_factor: float
    remote_factor: float


def parse_geography(data: dict[str, object]) -> Geography:
    opts = read_table(
        data,
        "geography",
        (
            "preferred",
            "less_preferred",
            "preferred_factor",
            "other_factor",
            "less_factor",
            "remote_factor",
        ),
    )

    def area(name: str) -> dict[str, tuple[str, ...]]:
        table = read_table(opts, name, tuple(_STATES))
        return {state: terms(table, state) for state in table}

    def factor(name: str, default: float) -> float:
        value = opts.get(name, default)
        if (
            not isinstance(value, (float, int))
            or isinstance(value, bool)
            or not 0 <= value <= 1
        ):
            raise ValueError("Geographic factors must be numbers from zero to one.")
        return float(value)

    preferred = area("preferred")
    less = area("less_preferred")
    if any(
        set(names).intersection(less.get(state, ()))
        for state, names in preferred.items()
    ):
        raise ValueError("A location cannot belong to both tiers in the same state.")
    return Geography(
        preferred,
        less,
        factor("preferred_factor", 1),
        factor("other_factor", 0.7),
        factor("less_factor", 0.5),
        factor("remote_factor", 1),
    )


def _state(name: str) -> str | None:
    if name in _STATES:
        return name
    return _NAMES.get(name.lower())


def _options(location: str) -> list[str]:
    """Keep city/state pairs together while splitting comma-separated alternatives."""
    options = []
    for part in _SPLIT.split(location):
        fields = [s.strip() for s in part.split(",") if s.strip()]
        while fields:
            place = fields.pop(0)
            if fields and (
                (
                    _state(fields[0])
                    and not (
                        _US_CITIES.fullmatch(place)
                        and fields[0].lower() == "new york"
                        and place.lower() != "new york"
                    )
                )
                or re.fullmatch(_COUNTRY, fields[0], re.IGNORECASE)
                or _FOREIGN.fullmatch(fields[0])
                and not _US_CITIES.search(place)
            ):
                place += ", " + fields.pop(0)
            options.append(place)
    return options


def _place(place: str, p: Geography) -> tuple[str, float, str]:
    place = re.sub(
        r"\b(?:hybrid|on[- ]?site|in office|greater|metro area|metropolitan area)\b",
        "",
        place,
        flags=re.IGNORECASE,
    ).strip(" ()-")
    country = bool(re.search(_COUNTRY, place, re.IGNORECASE))
    place = re.sub(_COUNTRY, "", place, flags=re.IGNORECASE).strip(" (),.-")
    if country and not place:
        return "yes", p.other_factor, "US location confirmed, metro unspecified"
    fields = [s.strip() for s in place.split(",")]
    state = _state(fields[-1]) if len(fields) > 1 else None
    city = fields[0]
    if len(fields) > 1 and _state(fields[0]) and not state:
        city, state = fields[1], _state(fields[0])
    if _FOREIGN.search(place) and not (
        state and city.lower() in {"paris", "london", "oxford", "ontario"}
    ):
        return "foreign", 0, "Non-US location"
    if len(fields) == 1:
        # A postal code alone can also be an international country code.
        if not country and (
            place in _STATES or place.lower() in {"georgia", "vancouver", "portland"}
        ):
            return "review", 0, "Ambiguous location or abbreviation"
        suffix = re.search(r"\s+([A-Z]{2})$", city)
        if suffix and suffix[1] in _STATES:
            state = suffix[1]
            city = city[: suffix.start()]
    for mapping, weight, reason in (
        (p.preferred, p.preferred_factor, "Preferred US metro"),
        (p.less_preferred, p.less_factor, "Less-preferred US metro"),
    ):
        for code, aliases in mapping.items():
            if (state is None or state == code) and city.casefold() in aliases:
                return "yes", weight, f"{reason} ({city}, {code})"
    if country or state or _US_CITIES.search(place) or place.lower() in _NAMES:
        return "yes", p.other_factor, "Other US location"
    return "review", 0, "Unrecognized or ambiguous location"


def _remote(job: JobPosting, loc: str, p: Geography) -> tuple[str, float, str]:
    """US work authorization, headquarters and salary disclosures are not permission."""
    body = job.description or ""
    text = loc + "\n" + body
    if re.search(
        r"\b(?:except|excluding|(?:work|reside|based|located|live|remote) outside(?: of)?|not available in|cannot work from|non[- ])\s*(?:the )?"
        + _COUNTRY,
        text,
        re.IGNORECASE,
    ) and not re.search(
        r"cannot work outside (?:the )?" + _COUNTRY, text, re.IGNORECASE
    ):
        return "foreign", 0, "US remote work excluded"
    if re.search(
        r"outside (?:of )?(?:the )?" + _COUNTRY + r"\s+only", text, re.IGNORECASE
    ):
        return "foreign", 0, "US remote work excluded"
    if re.search(
        r"\b(?:not (?:a )?remote|no remote work|remote work is not permitted|must work on[- ]site)\b",
        body,
        re.IGNORECASE,
    ):
        return "review", 0, "Conflicting remote and on-site requirements"
    restriction = re.compile(
        r"\b(?:must (?:currently )?(?:live|reside|be based|be located)|only (?:hire|hiring|available|open)|eligible states|following states|select states|certain states|excluding|except(?! for remote)|cannot hire|unable to hire|cannot employ|must be a resident|currently hire in|must work from|limited to|residency required|not available in|restricted to|residents of|remote (?:only )?(?:in|from)|work remotely (?:in|from)|within \d+ miles|must be within)\b",
        re.IGNORECASE,
    )
    for rule in restriction.finditer(body):
        clause = body[rule.start() : rule.end() + 95].split(". ")[0]
        if re.search(
            r"\b(?:states? (?:of residence|restrictions)|select states|certain states|following states|eligible states|miles|commuting distance)\b",
            clause,
            re.IGNORECASE,
        ) or _has_state(clause):
            return "review", 0, "Verify remote state or residency restriction"
    if re.search(r"\b(?:only|excluding|except|residents? only)\b", body, re.IGNORECASE):
        for sentence in re.split(r"[.!?;\n]", body):
            if _has_state(sentence) and re.search(
                r"\b(?:residents? only|only in|states? only|hiring only|not eligible|excluded|only hiring|applicants? only)\b",
                sentence,
                re.IGNORECASE,
            ):
                return "review", 0, "Verify remote state limits"
    if _FOREIGN.search(loc) and not re.search(_COUNTRY, loc, re.IGNORECASE):
        return "foreign", 0, "Non-US remote location"
    if _has_state(loc) or re.search(
        r"\b(?:select states|lower 48|contiguous|time ?zones?|hours|except|excluding|restrictions apply)\b",
        loc,
        re.IGNORECASE,
    ):
        return "review", 0, "Remote state, region or time-zone limits need verification"
    if re.search(
        r"\b(?:must (?:reside|live|be located|be based)|remote only) in (?:the )?(?:canada|uk|europe|germany|india|australia)\b",
        body,
        re.IGNORECASE,
    ):
        return (
            ("review", 0, "Conflicting remote countries")
            if re.search(_COUNTRY, loc, re.IGNORECASE)
            else ("foreign", 0, "Non-US residence required")
        )
    if re.search(
        r"\b(?:eastern|central|mountain|pacific) (?:us )?time zone\b",
        body,
        re.IGNORECASE,
    ):
        return "review", 0, "Verify remote time-zone requirements"
    allowed = re.search(
        r"\b(?:remote(?:ly)?(?: work)? (?:in|from|within|across)|work (?:remotely )?from|must (?:live|reside|be based|be located) in|cannot work outside|open to candidates in) (?:anywhere (?:in|within) )?(?:the )?"
        + _COUNTRY
        + r"(?! (?:time ?zones?|hours))",
        body,
        re.IGNORECASE,
    )
    if (
        allowed
        or re.search(_COUNTRY, loc, re.IGNORECASE)
        and not re.search(r"\b(?:office|headquarters)\b", loc, re.IGNORECASE)
    ):
        return (
            "yes",
            p.remote_factor,
            "US remote listed, no recognized state restriction",
        )
    return "review", 0, "US remote access unverified"


def _has_state(text: str) -> bool:
    return bool(
        re.search(r"\b(?:" + "|".join(_STATES) + r")\b", text)
        or re.search(
            r"\b(?:" + "|".join(_STATES.values()) + r")\b", text, re.IGNORECASE
        )
    )


def location_tier(job: JobPosting, p: Geography) -> tuple[str, float, str]:
    loc = job.location or ""
    remote = job.workplace_type == "remote" or bool(
        re.search(r"\bremote\b", loc + " " + job.title, re.IGNORECASE)
    )
    if remote and re.search(r"\bremote\b", job.title, re.IGNORECASE):
        suffix = job.title[job.title.lower().index("remote") :]
        if re.search(_COUNTRY, suffix, re.IGNORECASE):
            loc += " " + suffix
    if remote and not re.search(r"(?:hybrid|on-site)", loc, re.IGNORECASE):
        return _remote(job, loc, p)
    choices = [
        _place(part, p)
        for part in _options(loc)
        if not re.search(r"\bremote\b", part, re.IGNORECASE)
    ]
    us = [x for x in choices if x[0] == "yes"]
    if us:
        return max(us, key=lambda x: x[1])
    if choices and all(x[0] == "foreign" for x in choices):
        return "foreign", 0, "Non-US work location"
    return "review", 0, "Verify missing or ambiguous location"
