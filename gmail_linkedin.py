"""LinkedIn alert cards. Only direct, validated posting links establish identity."""

import re
from collections import defaultdict

from gmail_alerts import (
    HEADING,
    LINK,
    PARSER,
    Alert,
    Links,
    _assign,
    _generic,
    combine,
    posting,
    valid_title,
)
from job_scout.locations import _STATES

PROVIDER = "linkedin"
VERSION = 1
PREFIX = "https://www.linkedin.com/jobs/view/"
SOCIAL = re.compile(
    r"(?i)^(?:[\d,+]+\s+(?:school\s+)?(?:alum(?:ni|nus)?|connections?|applicants?)\b"
    r"|(?:this company is )?actively (?:hiring|recruiting)\b"
    r"|.{1,150}\b(?:is|are) hiring for\b|this is based on your\b|apply now\b|easy apply\b)"
)
PAY = re.compile(r"(?i)^(?:[$£€]|(?:USD|EUR|GBP)\s*)\s*\d")
TYPE = re.compile(
    r"(?i)full[ -]time|part[ -]time|contract|permanent|temporary|internship"
)
MODE = re.compile(r"(?i)\s*\((remote|hybrid|on[- ]?site)\)$")


def place_parts(value: str) -> tuple[list[str], str]:
    match = MODE.search(value)
    tokens = [v.strip().casefold() for v in MODE.sub("", value).split(",")]
    if len(tokens) > 2 and tokens[-1] in {
        "united states",
        "united states of america",
        "usa",
        "us",
    }:
        tokens.pop()
    if len(tokens) == 2 and tokens[1].upper() in _STATES:
        tokens[1] = _STATES[tokens[1].upper()].casefold()
    return tokens, match[1] if match else ""


def compatible_place(left: str, right: str) -> str:
    """Prefer more detailed evidence for this ID, never merge two different states."""
    a, x = place_parts(left)
    b, y = place_parts(right)
    if x and y and re.sub("[- ]", "", x.lower()) != re.sub("[- ]", "", y.lower()):
        return ""
    if a != b and not (
        a[0] == b[0] and min(len(a), len(b)) == 1 and max(len(a), len(b)) == 2
    ):
        return ""
    best = right if len(b) > len(a) else left
    if (x or y) and not MODE.search(best):
        return f"{best} ({x or y})"
    return best


class Cards(Links):
    """Read each anchor before the shared HTML fallback flattens its table rows."""

    def __init__(self, key: str, date: str):
        super().__init__(PROVIDER)
        self.key = key
        self.date = date
        self.text: list[str] = []
        self.cards: list[Alert] = []
        self.nested: list[str] = []
        self.disputed: set[str] = set()
        self.headings: set[str] = set()
        self.titles: dict[str, list[str]] = defaultdict(list)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "a" and not self.skip:
            if self.href:
                # LinkedIn wraps a whole table in a posting link. The inner
                # title link must not reset the outer URL, label or text.
                url = posting(dict(attrs).get("href") or "", PROVIDER)
                if url and url != self.href:
                    self.disputed.update((self.href, url))
                self.nested.append(url)
                return
            self.text = []
        super().handle_starttag(tag, attrs)

    def handle_data(self, data: str) -> None:
        if self.nested and (self.nested[-1] != self.href or SOCIAL.match(data.strip())):
            return
        if self.href and not self.skip and data.strip():
            self.text.append(" ".join(data.split()))
        super().handle_data(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self.nested and not self.skip:
            self.nested.pop()
            return
        if tag == "a" and self.href and not self.skip and self.text:
            self.read_anchor(self.href)
        super().handle_endtag(tag)

    def read_anchor(self, url: str) -> None:
        title, *rows = self.text
        if HEADING.match(" ".join(self.text)):
            self.headings.add(url)
            return
        if self.link_field or SOCIAL.match(title) or not valid_title(title):
            return
        if not rows:
            self.titles[url].append(title)
            return
        match = re.fullmatch(r"(.+?)\s+[·•]\s+(.+)", rows[0])
        if not match:
            return
        card = Alert(
            self.key, self.date, PROVIDER, url, parser=PARSER, linkedin_version=VERSION
        )
        _assign(card, "title", title)
        _assign(card, "employer", match[1])
        _assign(card, "location", match[2])
        for text in rows[1:]:
            if PAY.match(text):
                _assign(card, "salary", text)
            elif TYPE.fullmatch(text):
                _assign(card, "employment_type", text)
            elif label := re.fullmatch(
                r"(?i)(salary|snippet|employment type):\s*(.+)", text
            ):
                _assign(card, label[1].lower().replace(" ", "_"), label[2])
        self.cards.append(card)


def clean(text: str) -> str:
    return "\n".join(
        line
        for line in text.splitlines()
        if LINK.search(line) or not SOCIAL.match(line.strip())
    )


def plain_body(body: str, structured: dict[str, list[Alert]]) -> str:
    """Keep same-ID titles literal, even when they contain the word 'at'."""
    lines = clean(body).splitlines()
    start = 0
    for index, line in enumerate(lines):
        if re.fullmatch(r"[^\w]{3,}", line):
            start = index + 1
        elif match := LINK.search(line):
            url = posting(match[0].rstrip(".,)"), PROVIDER)
            for card in structured.get(url, []):
                for pos in range(start, index):
                    if " ".join(lines[pos].split()) == card.title:
                        # Explicit title also protects against introductory prose.
                        lines[pos] = "Title: " + card.title
                        for earlier in range(start, pos):
                            lines[earlier] = ""
                        break
            start = index + 1
        elif PAY.match(line.strip()):
            lines[index] = "Salary: " + line.strip()
    return "\n".join(lines)


def extract_cards(parts: list[tuple[bool, str]], key: str, date: str) -> list[Alert]:
    structured: dict[str, list[Alert]] = defaultdict(list)
    headings: set[str] = set()
    disputed: set[str] = set()
    titles: dict[str, list[str]] = defaultdict(list)
    markup = []
    plain = []
    for html, body in parts:
        if not html:
            plain.append(body)
            continue
        reader = Cards(key, date)
        reader.feed(body)
        reader.close()
        headings.update(reader.headings)
        disputed.update(reader.disputed)
        for c in reader.cards:
            structured[c.url].append(c)
        for url, values in reader.titles.items():
            titles[url].extend(values)
        markup.append((True, clean("".join(reader.lines))))
    fallback = {c.url: c for c in _generic(markup, PROVIDER, key, date)}
    text = {
        c.url: c
        for c in _generic(
            [(False, plain_body(body, structured)) for body in plain],
            PROVIDER,
            key,
            date,
        )
    }
    results: list[Alert] = []
    for url in dict.fromkeys(
        [*fallback, *structured, *text, *sorted(headings | disputed)]
    ):
        if len(results) >= 40:
            break
        if url in disputed:
            results.append(
                Alert(
                    key,
                    date,
                    PROVIDER,
                    url,
                    conflict=True,
                    invalid_reason="nested posting identity conflict",
                    parser=PARSER,
                    linkedin_version=VERSION,
                )
            )
            continue
        evidence = structured.get(url, []).copy()
        if url in headings and not evidence and not titles[url]:
            results.append(
                Alert(
                    key,
                    date,
                    PROVIDER,
                    url,
                    invalid_reason="section heading",
                    parser=PARSER,
                    linkedin_version=VERSION,
                )
            )
            continue
        if not evidence and url in fallback:
            evidence.append(fallback[url])
        if url in text:
            other = text[url]
            # A postal code alone cannot contradict or replace a named place.
            if (
                evidence
                and evidence[0].location
                and re.fullmatch(r"\d{5}(?:-\d{4})?", other.location)
            ):
                other.location = ""
            evidence.append(other)
        if url in structured:
            for title in titles[url]:
                evidence.append(Alert(key, date, PROVIDER, url, title=title))
        for c in evidence:
            c.linkedin_version = VERSION
        if not evidence:
            continue
        result = combine(evidence)
        if not result.employment_type and (
            term := re.search(r"(?i)\b(?:full|part)[- ]time\b", result.title)
        ):
            result.employment_type = term[0]
        results.append(result)
    return results


def complete(card: Alert) -> bool:
    """A contextual link is accounted for, but never a job by itself."""
    if not card.title:
        return (
            card.invalid_reason == "section heading"
            and not card.employer
            and not card.location
        )
    return bool(
        valid_title(card.title)
        and not SOCIAL.match(card.title)
        and card.employer
        and card.location
    )
