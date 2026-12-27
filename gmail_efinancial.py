"""Local eFinancialCareers digest parsing. Never dereference an email link."""

import re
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
VERSION = 1
APPLY = re.compile(r"(?i)^\s*apply\s+now\s*[:：]?\s*")
TERMS = re.compile(
    r"(?i)\b(?:full[- ]?time|part[- ]?time|permanent|contract(?:or)?|temporary|internship|freelance|fixed[- ]term)\b"
)
PAY = re.compile(
    r"(?i)^(?:salary|pay|compensation|competitive|negotiable|market rate|not disclosed|undisclosed|[$£€]|(?:USD|EUR|GBP)\b|[\d,.]+[kK]?\s*(?:-|–|per|USD|EUR|GBP))"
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
        if value.casefold() not in PLACEHOLDER:
            _assign(card, field, value)

    candidates = []
    for block in blocks:
        details = []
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
    if not candidates:
        return card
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
        return card
    if (
        location_like(first)
        and len(parts) == 1
        and not re.search(r"(?i)\s+(?:at|[|•·])\s+", first)
    ):
        put("location", first)
        return card
    pair = re.split(r"(?i)\s+(?:at|[|•·])\s+", first, maxsplit=1)
    if not valid_title(pair[0]) or (
        len(parts) == 1 and len(pair) == 1 and not supported(first)
    ):
        return card
    if (
        len(pair) == 1
        and len(rest) == 1
        and location_like(rest[0])
        and re.search(r"(?i)\b(?:inc|llc|ltd|corp|gmbh)\.?$", first)
        and not supported(first)
    ):
        put("employer", first)
        put("location", rest[0])
        return card
    put("title", pair[0])
    if len(pair) == 2:
        put("employer", pair[1])
        if rest:
            put("location", rest[0])
    elif len(rest) >= 2:
        put("employer", rest[0])
        put("location", rest[1])
    elif rest:
        value = rest[0]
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
        elif re.search(r"(?i)\b(?:inc|llc|ltd|corp|gmbh)\.?$", value):
            put("employer", value)
    return card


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
