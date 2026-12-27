"""Read Indeed heading links and adjacent metadata inside one recommendation table."""

import re
from html.parser import HTMLParser

from gmail_alerts import PARSER, Alert, _assign, combine, posting

VERSION = 2
PROVIDER = "indeed"
PREFIX = "https://www.indeed.com/viewjob?jk="
_LOCATION = re.compile(
    r"(?:(?:Hybrid(?: work)?|Remote) in )?(?:[A-Za-zÀ-ž .’'-]+, "
    r"(?:AL|AK|AZ|AR|CA|CO|CT|DE|DC|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|MD|MA|MI|MN|MS|MO|MT|NE|NV|NH|NJ|NM|NY|NC|ND|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VT|VA|WA|WV|WI|WY|United States|USA|UK|Canada|United Kingdom)"
    r"(?: \d{5}(?:-\d{4})?)?|Remote|United States)(?: \((?:Remote|Hybrid|On-site)\))?",
    re.IGNORECASE,
)
_NOISE = re.compile(
    r"\b(?:apply|application|ratings?|reviews?|stars?|sponsored|jobs?|hiring|alert|unsubscribe|settings|indeed|salary|pay|benefits|posted|ago|view|recommended|sign in|join now|click here|subscribe|manage|preferences|more like this|new today|see more|learn more|employer response|a year|an hour|hybrid|on.site|remote|full.time|part.time)\b|[$€£★☆]|\d\.\d",
    re.IGNORECASE,
)


_TYPE = re.compile(
    r"(?i)(?:full[ -]time|part[ -]time|contract|temporary|internship|permanent)"
)
_PAY = re.compile(r"(?i)^(?:(?:from|up to|salary:) )?[$£€]\s*\d")


def metadata(card: Alert, lines: list[str]) -> Alert:
    candidates = []
    for value in lines:
        if _TYPE.fullmatch(value):
            _assign(card, "employment_type", value)
        elif _PAY.match(value):
            _assign(card, "salary", value)
        elif _LOCATION.fullmatch(value):
            _assign(card, "location", value)
        elif (
            not card.location
            and (
                # Degree-marked numeric brands differ from decimal star ratings.
                re.fullmatch(r"\d{2,3}\.\d{2}°", value)
                or (not _NOISE.search(value) and re.search("[a-zA-Z]", value))
            )
            and (
                "," not in value
                or re.search(r"(?i), (?:inc|llc|ltd|corp|lp)\.?$", value)
            )
        ):
            candidates.append(value)
    if len(candidates) == 1 and (
        card.location or re.search(r"(?i)\b(?:inc|llc|ltd|corp|lp)\.?$", candidates[0])
    ):
        _assign(card, "employer", candidates[0])
    return card


class Cards(HTMLParser):
    """A heading starts a card. Keep nested layout rows inside the heading table."""

    def __init__(self, key: str, date: str) -> None:
        super().__init__()
        self.key, self.date = key, date
        self.depth = 0
        self.owner = 0
        self.supplement = False
        self.heading = False
        self.link = ""
        self.card: Alert | None = None
        self.text: list[str] = []
        self.lines: list[str] = []
        self.cards: dict[str, Alert] = {}
        self.skip = ""

    def flush(self) -> None:
        value = " ".join("".join(self.text).split())
        self.text.clear()
        # Only explicit pay/type rows may follow the heading table in
        # its immediate wrapper. Never take company or location from there.
        if self.supplement and not (_TYPE.fullmatch(value) or _PAY.match(value)):
            return
        if value and self.card and len(self.lines) < 12:
            self.lines.append(value)

    def finish(self) -> None:
        self.flush()
        if self.card:
            card = metadata(self.card, self.lines)
            if card.url in self.cards:
                self.cards[card.url] = combine([self.cards[card.url], card])
            elif len(self.cards) < 40:
                self.cards[card.url] = card
        self.card = None
        self.supplement = False
        self.lines.clear()
        self.link = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self.skip:
            return
        if tag in {"script", "style", "nav", "footer"}:
            self.skip = tag
            return
        if tag == "table":
            self.flush()
            self.depth += 1
            self.heading = False
        elif re.fullmatch("h[1-6]", tag):
            self.finish()
            self.heading = True
        elif tag == "a":
            url = posting(dict(attrs).get("href") or "", PROVIDER)
            if self.heading or (url and self.card and url != self.card.url):
                self.finish()
                if self.heading and url.startswith(PREFIX):
                    self.link = url
        elif tag in {"tr", "td", "br", "div", "p", "span"} and not self.link:
            self.flush()

    def handle_endtag(self, tag: str) -> None:
        if self.skip:
            if tag == self.skip:
                self.skip = ""
            return
        if tag == "a" and self.link:
            self.owner = self.depth
            self.card = Alert(
                self.key,
                self.date,
                PROVIDER,
                self.link,
                parser=PARSER,
                indeed_version=VERSION,
            )
            _assign(self.card, "title", "".join(self.text))
            self.link = ""
            self.text.clear()
        elif tag == "table":
            self.flush()
            self.depth = max(0, self.depth - 1)
            if self.card and self.depth == self.owner - 1:
                self.supplement = True
            if self.depth == 0 or self.depth < self.owner - 1:
                self.finish()
        elif re.fullmatch("h[1-6]", tag):
            self.heading = False
            self.text.clear()
        elif tag in {"td", "tr", "div", "p", "span"} and not self.link:
            self.flush()

    def handle_data(self, data: str) -> None:
        if not self.skip and (self.link or self.card):
            self.text.append(data)
