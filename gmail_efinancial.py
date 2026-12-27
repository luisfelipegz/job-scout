"""Local eFinancialCareers digest parsing. Never dereference an email link."""

import re
from collections.abc import Callable
from urllib.parse import urlsplit

from gmail_alerts import (
    LINK,
    PARSER,
    Alert,
    _assign,
    _generic,
    combine,
    posting,
    valid_title,
)

PROVIDER = "efinancialcareers"
VERSION = 2
SEPARATOR = re.compile(r"\s+(?:at|[|•·])\s+", re.IGNORECASE)
CORPORATE = re.compile(
    r"\b(?:inc|llc|ltd|limited|corp|corporation|gmbh|llp|plc)\.?$", re.IGNORECASE
)
MODE = re.compile(r"(?:hybrid|remote|on[- ]?site)", re.IGNORECASE)
APPLY = re.compile(r"(?i)^\s*apply\s+now\s*[:：]?\s*")
TERMS = re.compile(
    r"(?i)\b(?:full[- ]?time|part[- ]?time|permanent|contract(?:or)?|temporary|internship|freelance|fixed[- ]term)\b"
)
PAY = re.compile(
    r"(?ix)^(?:"
    r"(?:total\s+comp(?:ensation)?|base(?:\s+(?:pay|salary))?|salary|pay|compensation)"
    r"\s*(?:[-:–—]|[$£€]|\d|USD\b|EUR\b|GBP\b|of\b|range\b|package\b)"
    r"|(?:very\s+)?(?:competitive|negotiable|market\s+rate|not\s+disclosed|undisclosed)\b"
    r"|(?:attractive|excellent|generous|highly\s+competitive)\s+(?:package|salary|compensation|pay)\b"
    r"|[$£€]|(?:USD|EUR|GBP)\s*\d|\d{1,3}(?:,\d{3})+\b"
    r"|[\d,.]+k?\s*(?:[-–—]|to\b|per\b|USD|EUR|GBP))"
)
HEADER = re.compile(
    r"(?i)^(?:hi\b|hello\b|dear\b|view (?:online|in browser)|(?:\d+ )?latest jobs|your best job now|recommended job|unsubscribe|privacy|job alerts?\b)"
)
LABEL = re.compile(
    r"(?i)^(title|position|employer|company|location|employment type|salary|compensation):\s*(.*)"
)
PLACEHOLDER = {
    "n/a",
    "unknown",
    "not specified",
    "not available",
    "-",
    "—",
    "confidential",
}


def identifier(url: str) -> str:
    clean = posting(url, PROVIDER)
    if not clean:
        return ""
    parts = urlsplit(clean)
    if parts.hostname not in {"www.efinancialcareers.com", "efinancialcareers.com"}:
        return ""
    match = re.fullmatch(r"/jobs-[\w.,-]+\.id([0-9]+)/?", parts.path)
    return match[1] if match else ""


def location_like(value: str) -> bool:
    return bool(
        re.search(
            r"(?i)\b(remote|hybrid|on[- ]site|united states|united kingdom)\b|,\s*([a-z]{2,3}|[\w ]+)$",
            value,
        )
    )


def title_suffix(text: str, url: str) -> bool:
    """Corroborate a complete visible phrase, never synthesize a title from a URL."""
    words = re.findall(r"[^\W_]+", text.casefold())
    path = urlsplit(url).path.partition(".id")[0]
    tokens = re.findall(r"[^\W_]+", path.casefold())
    return bool(words and tokens[-len(words) :] == words)


def needs_recovery(card: Alert) -> bool:
    """Only incomplete primary evidence or signs of a displaced title."""
    return bool(
        not valid_title(card.title)
        or not card.employer
        or not card.location
        or CORPORATE.search(card.location)
        or (
            SEPARATOR.search(card.employer)
            and title_suffix(f"{card.title} {card.employer}", card.url)
        )
    )


def metadata(
    lines: list[str], url: str, key: str, date: str, html_lines: set[str]
) -> Alert:
    card = Alert(key, date, PROVIDER, url, parser=PARSER, ef_version=VERSION)
    # A header block precedes the title block. Later blocks contain terms,
    # compensation and optional ancillary information, not another vacancy.
    blocks: list[list[str]] = [[]]
    for line in lines:
        if not line or re.fullmatch(r"[-=_]{3,}", line):
            if blocks[-1]:
                blocks.append([])
            continue
        if HEADER.match(line) or LINK.search(line) or "@" in line or len(line) > 250:
            blocks = [[]]
            continue
        blocks[-1].append(line)
    slug = set(re.findall(r"\w+", urlsplit(url).path.replace("_", " ").casefold()))

    def supported(title: str) -> bool:
        words = set(re.findall(r"\w+", title.casefold()))
        return bool(words and words <= slug)

    def put(field: str, value: str) -> None:
        if field == "location" and CORPORATE.search(value):
            return
        if value.casefold() not in PLACEHOLDER:
            _assign(card, field, value)

    modes: list[str] = []
    candidates = []
    for block in blocks:
        details: list[str] = []
        for line in block:
            label = LABEL.match(line)
            if label:
                field = label[1].lower()
                put(
                    {
                        "position": "title",
                        "company": "employer",
                        "employment type": "employment_type",
                        "compensation": "salary",
                    }.get(field, field),
                    label[2],
                )
            elif MODE.fullmatch(line):
                if len(details) == 2 and not location_like(details[1]):
                    details.append(line)
                else:
                    modes.append(line)
            elif PAY.search(line):
                put("salary", line)
            elif (
                TERMS.search(line)
                and (
                    TERMS.match(line) or re.match(r"(?i)^(hybrid|remote|on.site)", line)
                )
                and not supported(line)
            ):
                put("employment_type", line)
            elif not re.match(
                r"(?i)^(?:posted |updated |\d+ (?:days?|hours?) ago|easy apply|view job)",
                line,
            ):
                details.append(line)
        if details:
            candidates.append(details)
    # The shared location field can retain a separate workplace qualifier.
    # Apply it after parsing so conditions never compete for the identity slot.
    align(card, candidates, url, html_lines, supported, put)
    for mode in modes:
        put("location", mode)
    return card


def align(
    card: Alert,
    candidates: list[list[str]],
    url: str,
    html_lines: set[str],
    supported: Callable[[str], bool],
    put: Callable[[str, str], None],
) -> None:
    if not candidates:
        return
    structured = [
        block
        for block in candidates
        if valid_title(block[0])
        and (len(block) >= 3 or (len(block) == 2 and SEPARATOR.search(block[0])))
    ]
    candidates = structured or candidates
    # Only select visible text. Slug agreement can disambiguate a digest intro.
    parts = next(
        (
            b
            for b in reversed(candidates)
            if supported(b[0]) and not location_like(b[0])
        ),
        next((b for b in reversed(candidates) if len(b) >= 2), candidates[-1]),
    )
    first, *rest = parts
    if card.title:
        return
    if (
        location_like(first)
        and len(parts) == 1
        and not SEPARATOR.search(first)
        and not CORPORATE.search(first)
    ):
        put("location", first)
        return
    # Separate employer and location rows outrank punctuation inside a title.
    # A trailing workplace mode alone is not a separate geographic row.
    pair = SEPARATOR.split(first, maxsplit=1)
    first_is_place = bool(
        rest and location_like(rest[0]) and not CORPORATE.search(rest[0])
    )
    separate = len(rest) >= 2 and not (
        first_is_place
        and (MODE.fullmatch(rest[1]) or (len(pair) == 2 and location_like(rest[1])))
    )
    if (
        separate
        or (rest and CORPORATE.search(rest[0]))
        or card.employer
        or title_suffix(first, url)
    ):
        pair = [first]
    elif len(pair) == 2:
        # An internal separator can precede a real employer delimiter.
        for boundary in SEPARATOR.finditer(first):
            if title_suffix(first[: boundary.start()], url):
                pair = [first[: boundary.start()], first[boundary.end() :]]
    if not valid_title(pair[0]) or (
        len(parts) == 1 and len(pair) == 1 and not supported(first)
    ):
        return
    if (
        len(pair) == 1
        and len(rest) == 1
        and location_like(rest[0])
        and CORPORATE.search(first)
        and not supported(first)
    ):
        put("employer", first)
        put("location", rest[0])
        return
    put("title", pair[0])
    if len(pair) == 2:
        put("employer", pair[1])
        for place in rest:
            if not MODE.fullmatch(place) or not card.location:
                put("location", place)
    elif separate:
        if first_is_place and location_like(rest[1]) and not MODE.fullmatch(rest[1]):
            put("location", rest[0])
        else:
            put("employer", rest[0])
        put("location", rest[1])
        for extra in rest[2:]:
            if location_like(extra) and not MODE.fullmatch(extra):
                put("location", extra)
    elif rest:
        value = rest[0]
        if CORPORATE.search(value):
            put("employer", value)
            return
        combined = re.split(r"\s+(?:[|·•–—-]|in)\s+", value, maxsplit=1)
        # Only accept an HTML split when both fragments exactly reconstruct
        # this card's text. No association by link order or tracking tokens.
        splits = [
            (value[:i].strip(), value[i + 1 :].strip())
            for i, ch in enumerate(value)
            if ch in " ,"
            and value[:i].strip() in html_lines
            and value[i + 1 :].strip() in html_lines
        ]
        if len(combined) == 1 and len(splits) == 1:
            combined = list(splits[0])
        if (
            len(combined) == 1
            and value.count(",") == 1
            and supported(value.split(",")[1])
            and not supported(value.split(",")[0])
        ):
            combined = value.split(",")
        if len(combined) == 1 and value.count(",") >= 2:
            combined = value.rsplit(",", 2)
            combined = [combined[0], ",".join(combined[1:])]
        if len(combined) == 2:
            put("employer", combined[0].strip())
            put("location", combined[1].strip())
        elif location_like(value):
            put("location", value)
    return


def extract_cards(parts: list[tuple[bool, str]], key: str, date: str) -> list[Alert]:
    found: dict[str, Alert] = {}
    html_lines = {
        " ".join(line.split())
        for html, body in parts
        if html
        for line in body.splitlines()
        if line.strip() and not LINK.search(line)
    }
    for html, body in parts:
        if html:
            continue
        lines: list[str] = []
        waiting = False
        for raw in body.splitlines():
            line = " ".join(raw.split())
            marker = APPLY.match(line)
            if marker or (waiting and line):
                target = line[marker.end() :] if marker else line
                if not target:
                    waiting = True
                    continue
                waiting = False
                match = LINK.fullmatch(target.strip("<>"))
                url = posting(match[0], PROVIDER) if match else ""
                number = identifier(url)
                if number and (number in found or len(found) < 40):
                    card = metadata(lines, url, key, date, html_lines)
                    found[number] = (
                        combine([found[number], card]) if number in found else card
                    )
                lines = []
            elif LINK.search(line):
                lines = []
            else:
                lines.append(line)
    # Only direct validated links can connect the two representations.
    # Never let a tracking anchor supply an identity by order alone.
    if found:
        for other in _generic([part for part in parts if part[0]], PROVIDER, key, date):
            number = identifier(other.url)
            if number in found:
                found[number] = combine([found[number], other])
    return list(found.values())
