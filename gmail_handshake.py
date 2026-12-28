"""Offline decoding of Handshake alert links and row-scoped recommendations."""

import base64
import re
import zlib
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlsplit

from gmail_alerts import PARSER, Alert, combine, posting, valid_title

VERSION = 1
PROVIDER = "handshake"
HOSTS = {"email.g.joinhandshake.com", "email.notifications.joinhandshake.com"}
MAX_RAW = 16384


def destination(link: str) -> str:
    """Return only a canonical posting, never an arbitrary redirect target."""
    if len(link) > 4096 or re.search(r"[\x00-\x20\\\x7f]", link):
        return ""
    try:
        url = urlsplit(link)
        if url.scheme != "https" or url.fragment:
            return ""
        if url.netloc in HOSTS:
            if url.query or not re.fullmatch(r"/c/[A-Za-z0-9_-]+", url.path):
                return ""
            token = url.path[3:]
            packed = base64.urlsafe_b64decode(token + "=" * (-len(token) % 4))
            stream = zlib.decompressobj()
            raw = stream.decompress(packed, MAX_RAW + 1)
            if len(raw) > MAX_RAW or not stream.eof or stream.unused_data:
                return ""
            query = raw.decode()
            if re.search(r"%(?![a-fA-F0-9]{2})", query):
                return ""
            params = parse_qs(
                query, keep_blank_values=True, max_num_fields=48, errors="strict"
            )
            targets = params.get("l", [])
            if len(targets) != 1 or any(
                re.search(r"https?://", v, re.IGNORECASE)
                for k, vs in params.items()
                if k != "l"
                for v in vs
            ):
                return ""
            link = targets[0]
            if len(link) > 4096 or re.search(r"[\x00-\x20\\\x7f]", link):
                return ""
            url = urlsplit(link)
        if (
            url.scheme != "https"
            or url.netloc != "app.joinhandshake.com"
            or url.fragment
        ):
            return ""
        if not re.fullmatch(
            r"/(?:(?:stu|edu|public)/)?(?:jobs|job-search)/[0-9]+/?", url.path
        ):
            return ""
        for name, values in parse_qs(url.query, max_num_fields=60).items():
            if name.lower() in {
                "url",
                "redirect",
                "redirect_url",
                "target",
                "destination",
                "dest",
                "l",
            } or any(re.search(r"https?://", v, re.IGNORECASE) for v in values):
                return ""
        return posting("https://app.joinhandshake.com" + url.path, PROVIDER)
    except (ValueError, zlib.error):
        return ""


def conditions(card: Alert, line: str) -> bool:
    """Keep compensation notation and workplace qualifiers verbatim."""
    for value in map(str.strip, line.split("•")):
        if re.match(r"^(?:USD |CAD )?[$£€]\s*\d", value):
            field = "salary"
        elif re.fullmatch(
            r"(?i)(?:full|part)[ -]time|internship|contract|temporary", value
        ):
            field = "employment_type"
        elif value and not re.search(
            r"(?i)unsubscribe|apply now|view more|https?://|@", value
        ):
            field = "location"
        else:
            return False
        if getattr(card, field):
            return False
        setattr(card, field, value)
    return bool(card.employment_type or card.salary)


class Cards(HTMLParser):
    """Pair logo and text anchors only within their own table row."""

    def __init__(self, key: str, date: str):
        super().__init__()
        self.key = key
        self.date = date
        self.rows: list[list[tuple[str, list[str]]]] = []
        self.depth = 0
        self.cards: dict[str, Alert] = {}
        self.blocked: set[str] = set()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "tr":
            self.rows.append([])
        elif tag == "a" and self.rows:
            links = [v for k, v in attrs if k == "href" and v]
            url = destination(links[0]) if len(links) == 1 and not self.depth else ""
            self.rows[-1].append((url, []))
            self.depth += 1

    def handle_data(self, data: str) -> None:
        if self.depth and self.rows and self.rows[-1] and data.strip():
            self.rows[-1][-1][1].append(" ".join(data.split()))

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self.depth:
            self.depth -= 1
        if tag != "tr" or not self.rows:
            return
        anchors = self.rows.pop()
        if not self.rows:
            self.depth = 0
        ids = {url for url, _ in anchors}
        if len(ids) != 1 or "" in ids or self.depth:
            self.blocked.update(ids)
            return
        for url, lines in anchors:
            if len(lines) != 3 or not valid_title(lines[1]):
                continue
            card = Alert(
                self.key,
                self.date,
                PROVIDER,
                url,
                lines[1],
                lines[0],
                parser=PARSER,
                handshake_version=VERSION,
            )
            if not conditions(card, lines[2]):
                continue
            if url in self.cards or len(self.cards) < 40:
                self.cards[url] = combine(
                    [self.cards[url], card] if url in self.cards else [card]
                )


def extract_cards(parts: list[tuple[bool, str]], key: str, date: str) -> list[Alert]:
    from gmail_alerts import _flatten, _generic

    cards: dict[str, Alert] = {}
    blocked: set[str] = set()
    fallback = []
    for html, body in parts:
        if html:
            parser = Cards(key, date)
            parser.feed(body)
            parser.close()
            blocked.update(parser.blocked)
            for url, card in parser.cards.items():
                cards[url] = combine([cards[url], card]) if url in cards else card
            if any(host in body.lower() for host in HOSTS):
                continue
            body = _flatten(body, PROVIDER)
        fallback.append((html, body))
    # Unlinked plain text cannot establish an identity. Keep existing direct
    # permalinks and compatible evidence explicitly keyed by the same URL.
    for extra in _generic(fallback, PROVIDER, key, date):
        extra.handshake_version = VERSION
        cards[extra.url] = (
            combine([cards[extra.url], extra]) if extra.url in cards else extra
        )
    return [c for url, c in cards.items() if url not in blocked][:40]
