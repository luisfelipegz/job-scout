"""Glassdoor alert extraction from bounded, direct listing anchors only."""

import re
from html.parser import HTMLParser

from gmail_alerts import (
    PARSER,
    Alert,
    _assign,
    _flatten,
    _generic,
    combine,
    posting,
    valid_title,
)

PROVIDER = "glassdoor"
VERSION = 1
NOISE = re.compile(
    r"^(?:easy apply|apply now|quick apply|application instructions|employer rating|"
    r"sign up|job alert|visit our|discover more|join now|get more jobs|click here|"
    r"new today|be among|hiring now|show more|more jobs|promoted|sponsored|sign in|"
    r"explore jobs|find jobs|you.re a|great fit|new jobs|recommended jobs|posted|"
    r"save job|manage alerts|see more|view job|learn more|\d+\s*[dhmw])\b"
    r"|[★☆]|^(?:rating:? *)?\d(?:\.\d+)?\s*(?:stars?|/5)?$",
    re.IGNORECASE,
)
PLACE = re.compile(
    r"(?i)(?:remote|united states|hybrid|[\w .’'-]+, [a-z]{2}(?: \d{5})?(?: \((?:remote|hybrid)\))?)"
)
TYPE = re.compile(
    r"(?i)(?:full[ -]time|part[ -]time|contract|temporary|internship|permanent)"
)


def metadata(card: Alert, spans: list[str], paragraphs: list[str]) -> None:
    for value in spans:
        if valid_title(value) and not (
            NOISE.search(value)
            or PLACE.fullmatch(value)
            or TYPE.fullmatch(value)
            or re.search(r"[$£€]", value)
        ):
            _assign(card, "employer", value)
    for index, value in enumerate(paragraphs):
        if not value or NOISE.search(value):
            continue
        if re.search(r"[$£€]\s*\d", value):
            _assign(card, "salary", value)
        elif TYPE.fullmatch(value):
            _assign(card, "employment_type", value)
        elif index <= 1 and PLACE.fullmatch(value):
            _assign(card, "location", value)
        elif index == 0:
            _assign(card, "title", value)
        elif (
            index == 1
            and card.title
            and re.fullmatch(r"[A-Za-z .’'-]{2,60}", value)
            and valid_title(value)
        ):
            _assign(card, "location", value)


class Cards(HTMLParser):
    """Capture leaf employer spans and entire paragraphs inside one anchor."""

    def __init__(self, key: str, date: str) -> None:
        super().__init__()
        self.key, self.date = key, date
        self.cards: dict[str, Alert] = {}
        self.url = ""
        self.spans: list[str] = []
        self.paragraphs: list[str] = []
        self.tag = ""
        self.text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "a":
            self.url = posting(dict(attrs).get("href") or "", PROVIDER)
            self.spans.clear()
            self.paragraphs.clear()
            self.tag = ""
        elif self.url and tag in {"p", "span"} and self.tag != "p":
            self.tag = tag
            self.text.clear()

    def handle_data(self, data: str) -> None:
        if self.tag:
            self.text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if not self.url:
            return
        if tag == self.tag:
            value = " ".join("".join(self.text).split())
            (self.spans if tag == "span" else self.paragraphs).append(value)
            self.tag = ""
        elif tag == "a":
            if (self.paragraphs or self.spans or "jobListingId=" in self.url) and (
                len(self.cards) < 40 or self.url in self.cards
            ):
                card = Alert(
                    self.key,
                    self.date,
                    PROVIDER,
                    self.url,
                    parser=PARSER,
                    glassdoor_version=VERSION,
                )
                metadata(card, self.spans, self.paragraphs)
                prior = self.cards.get(self.url)
                self.cards[self.url] = combine([prior, card]) if prior else card
            self.url = self.tag = ""


def extract_cards(parts: list[tuple[bool, str]], key: str, date: str) -> list[Alert]:
    cards: dict[str, Alert] = {}
    flat = []
    for html, body in parts:
        if html:
            parser = Cards(key, date)
            parser.feed(body)
            parser.close()
            for url, card in parser.cards.items():
                if url in cards:
                    cards[url] = combine([cards[url], card])
                elif len(cards) < 40:
                    cards[url] = card
            body = _flatten(body, PROVIDER)
        flat.append((html, body))
    for extra in _generic(flat, PROVIDER, key, date):
        if len(cards) < 40:
            extra.glassdoor_version = VERSION
            cards.setdefault(extra.url, extra)
    return list(cards.values())
