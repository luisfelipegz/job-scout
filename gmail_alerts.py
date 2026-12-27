"""Bounded, read-only alert intake. Never request URLs from messages."""

import base64
import re
import time
import tomllib
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.header import decode_header, make_header
from email.utils import getaddresses
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx

import gmail_auth
from job_scout.expansion.alerts import marketplace
from job_scout.expansion.intake import resolve
from job_scout.posting_identity import name, role

PARSER = 4
CONFIG = Path(__file__).with_suffix(".toml")
API = "https://gmail.googleapis.com/gmail/v1/users/me/messages"
DOMAINS = {
    "linkedin": "linkedin.com",
    "indeed": "indeed.com",
    "glassdoor": "glassdoor.com",
    "handshake": "joinhandshake.com",
    "efinancialcareers": "efinancialcareers.com",
}
Row = dict[str, Any]


@dataclass
class Alert:
    message: str
    date: str
    platform: str
    url: str
    title: str = ""
    employer: str = ""
    location: str = ""
    snippet: str = ""
    salary: str = ""
    seniority: str = ""
    conflict: bool = False
    parser: int = 0
    alternatives: dict[str, list[str]] = field(default_factory=dict)
    invalid_reason: str = ""


def domain(host: str, root: str) -> bool:
    return host == root or host.endswith("." + root)


def posting(link: str, platform: str, *, wrapped: bool = False) -> str:
    """Accept only job permalinks. Unwrap at most one explicit target offline."""
    if len(link) > 4096 or re.search(r"[\s\\\x00-\x1f]", link):
        return ""
    try:
        p = urlsplit(link)
        if p.scheme != "https" or not p.hostname or p.hostname != p.netloc:
            return ""
        query = parse_qs(p.query, max_num_fields=60)
    except ValueError:
        return ""
    if (
        resolve(link)
        and re.fullmatch(r"/[\w.-]+/(?:jobs/)?[\w.-]+(?:/apply)?/?", p.path, re.ASCII)
        and ".." not in p.path
    ):
        return f"https://{p.hostname}{p.path.rstrip('/')}"
    if not domain(p.hostname, DOMAINS[platform]):
        return ""
    targets = [
        v
        for k in ("url", "target", "redirect", "redirect_url", "dest", "destination")
        for v in query.get(k, [])
    ]
    if targets:
        return (
            posting(targets[0], platform, wrapped=True)
            if len(targets) == 1 and not wrapped
            else ""
        )
    match = marketplace(link)
    if match and match[0] == platform:
        prefix = (
            "www.linkedin.com/jobs/view"
            if platform == "linkedin"
            else "app.joinhandshake.com/stu/jobs"
        )
        return f"https://{prefix}/{match[1]}"
    for site, param in [
        ("indeed", "jk"),
        ("glassdoor", "jl"),
    ]:
        ids = query.get(param, [])
        if (
            platform == site
            and len(ids) == 1
            and re.fullmatch("[a-zA-Z0-9_-]{4,80}", ids[0])
        ):
            return (
                f"https://www.indeed.com/viewjob?jk={ids[0]}"
                if site == "indeed"
                else f"https://{p.hostname}{p.path}?jl={ids[0]}"
            )
    if platform == "efinancialcareers" and re.fullmatch(
        r"/jobs?[-/][\w.,-]*\d+/?", p.path
    ):
        return f"https://{p.hostname}{p.path}"
    return ""


HEADING = re.compile(
    r"(?i)^(?:[\W_]*)(?:more |other |recommended |\d+ )?(?:jobs?|positions?|roles?|opportunities) "
    r"(?:similar to|like|related to|based on|matching|recommended for|you (?:may|might)|for you)\b"
)
WORKPLACE = re.compile(r"(?i)\b(?:remote|hybrid|on[- ]?site)\b")
NOISE = re.compile(
    r"(?i)^(?:view (?:all|more|jobs?|details|posting|profile|in browser)|see (?:all|more|job)|apply(?: now| here| on linkedin)?|easy apply|"
    r"click here|details|save job|unsubscribe|manage|tracking|privacy|job alerts?|jobs (?:for|you)|edit alert|see how you compare|posted on|"
    r"recommended jobs|jobs matching|new jobs|top job picks|jobs you may|other jobs|show more|job recommendations|open in app|email preferences|your job|you (?:are receiving|received)|sent to|hi |hello |"
    r"home$|my network$|messaging$|notifications$|linkedin(?: corporation)?$|promoted|actively recruiting|be an early applicant|"
    r"\d+ (?:days?|hours?|minutes?|weeks?) ago|https?://|www\.)\b"
)
LABEL = re.compile(
    r"(?i)^(title|company|employer|location|salary|seniority|snippet):\s*(.*)$"
)
LINK = re.compile(r"""https://[^\s<>"']+""")
BOUNDARY = re.compile(r"^[\W_]{3,}$")


def valid_title(text: str) -> bool:
    text = text.strip()
    return (
        len(text) <= 180
        and any(c.isalpha() for c in text)
        and not HEADING.match(text)
        and not NOISE.match(text)
        and not LABEL.match(text)
        and not re.search(
            r"(?i)https?://|@|unsubscribe|trk=|utm_|^\$|^(?:n/a|unknown|job title|jobs?|logo|image|remote)$",
            text,
        )
    )


def _assign(card: Alert, key: str, value: str) -> None:
    value = " ".join(value.split())
    if not value or len(value) > 250 or re.search(r"(?i)https?://|@|utm_|trk=", value):
        return
    if key == "title" and not valid_title(value):
        if not card.title:
            card.invalid_reason = (
                "section heading" if HEADING.match(value) else "invalid title"
            )
        return
    previous = getattr(card, key)
    if not previous:
        setattr(card, key, value)
        if key == "title":
            card.invalid_reason = ""
        return
    if key not in ("employer", "title", "location"):
        return
    if key == "location":
        # A workplace mode alone can complement a city but never replace it.
        def split_location(v: str) -> tuple[str, str]:
            match = WORKPLACE.search(v)
            return name("", WORKPLACE.sub("", v))[1], match[0].lower().replace(
                "-", ""
            ).replace(" ", "") if match else ""

        city, mode = split_location(previous)
        other, style = split_location(value)
        if (not city or not other or city == other) and (
            not mode or not style or mode == style
        ):
            if (not city and other) or (not mode and style):
                if (not city and not style) or (not other and not mode):
                    setattr(
                        card,
                        key,
                        f"{value if other else previous} ({previous if other else value})",
                    )
                else:
                    setattr(card, key, value)
            return
    elif key == "employer":
        if role(previous, "role") == role(value, "role"):
            return
    elif name("", previous) == name("", value):
        return
    card.conflict = True
    options = card.alternatives.setdefault(key, [previous])
    if value not in options and len(options) < 5:
        options.append(value)


def combine(cards: list[Alert]) -> Alert:
    """Keep structured evidence first. Blanks and headings cannot contradict a title."""
    first = cards[0]
    result = Alert(
        first.message, first.date, first.platform, first.url, parser=first.parser
    )
    for card in cards:
        result.conflict |= card.conflict
        if card.invalid_reason and not result.title:
            result.invalid_reason = card.invalid_reason
        for key in ("title", "employer", "location", "salary", "seniority", "snippet"):
            _assign(result, key, getattr(card, key))
            for value in card.alternatives.get(key, []):
                _assign(result, key, value)
    return result


class Links(HTMLParser):
    """Keep job anchors attached to their own labels, even inside nested tables."""

    def __init__(self, platform: str) -> None:
        super().__init__()
        self.platform = platform
        self.lines: list[str] = []
        self.skip = ""
        self.href: str | None = None
        self.label: list[str] = []
        self.accessible = ""
        self.company_link = False
        self.link_field = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in ("style", "script", "template", "nav", "footer"):
            self.skip = self.skip or tag
        if self.skip:
            return
        if self.href is not None and tag in ("br", "p", "div", "span"):
            self.label.append("\n")
            return
        if tag == "a":
            attrs_map = dict(attrs)
            href = attrs_map.get("href") or ""
            self.href = posting(href, self.platform)
            self.company_link = "/company/" in href
            match = re.search(
                r"(?:^|[-_ ])(company|employer|location)(?:[-_ ]|$)",
                attrs_map.get("class") or "",
                re.IGNORECASE,
            )
            self.link_field = match[1] if match else ""
            self.accessible = (
                attrs_map.get("aria-label") or attrs_map.get("title") or ""
            )
            self.label = []
        elif tag in ("li", "article", "hr", "tr") or (
            tag == "div"
            and re.search(r"job[-_]card", dict(attrs).get("class") or "", re.IGNORECASE)
        ):
            self.lines.append("\n---\n")
        elif tag in ("p", "div", "br", "td", "h2", "h3", "span"):
            self.lines.append("\n")
            field = re.search(
                r"(?:^|[-_ ])(company|employer|location)(?:[-_ ]|$)",
                dict(attrs).get("class") or "",
                re.IGNORECASE,
            )
            if field:
                self.lines.append(field[1] + ": ")

    def handle_endtag(self, tag: str) -> None:
        if tag == self.skip:
            self.skip = ""
        if self.skip:
            return
        if tag == "a":
            label = "\n".join(
                " ".join(v.split())
                for v in "".join(self.label).splitlines()
                if v.strip()
            )
            if self.href:
                info = re.sub(
                    r"(?i)^(?:view|open) (?:job|position)(?: details)?(?: for|:)?\s+",
                    "",
                    self.accessible,
                ).strip()
                if (
                    info
                    and valid_title(info)
                    and (
                        re.search(r"(?i) at | · | • ", info)
                        or (not valid_title(label) and info != self.accessible)
                    )
                ):
                    self.lines.extend(["\n---\n", self.href, "\n", info, "\n"])
                if self.link_field and label:
                    self.lines.extend(
                        ["\n---\n", self.href, "\n", self.link_field, ": ", label, "\n"]
                    )
                elif label and HEADING.match(label):
                    self.lines.extend(
                        [
                            "\n---\n",
                            self.href,
                            "\nTitle: ",
                            label.splitlines()[0],
                            "\n---\n",
                        ]
                    )
                elif label and (
                    LABEL.match(label) or valid_title(label.splitlines()[0])
                ):
                    self.lines.extend(["\n---\n", self.href, "\n", label, "\n"])
                elif re.fullmatch(r"(?i)view job|apply now|details", label):
                    self.lines.extend(["\n", self.href, "\n---\n"])
                else:
                    self.lines.append("\n---\n")
            elif self.company_link and label:
                self.lines.extend(["\nCompany: ", label, "\n"])
            self.href = None
        elif tag in ("li", "article", "tr"):
            self.lines.append("\n---\n")
        elif tag in ("p", "div", "td", "h2", "h3"):
            self.lines.append("\n")

    def handle_data(self, data: str) -> None:
        if not self.skip and data.strip():
            (self.label if self.href is not None else self.lines).append(
                data.replace("\n", " ")
            )


def bodies(part: Row, platform: str, depth: int = 0) -> list[tuple[bool, str]]:
    if depth > 8 or part.get("filename") or part.get("body", {}).get("attachmentId"):
        return []
    if any(
        h["name"].lower() == "content-disposition"
        and "attachment" in h["value"].lower()
        for h in part.get("headers", [])
    ):
        return []
    mime = part.get("mimeType", "").lower()
    if mime.startswith("multipart/"):
        return [
            body
            for child in part.get("parts", [])[:30]
            for body in bodies(child, platform, depth + 1)
        ]
    if mime not in ("text/plain", "text/html"):
        return []
    data = part.get("body", {}).get("data", "")
    raw = base64.b64decode(
        data + "=" * (-len(data) % 4), altchars=b"-_", validate=True
    ).decode("utf8", "replace")
    if mime == "text/plain":
        return [(False, raw)]
    parser = Links(platform)
    parser.feed(raw)
    parser.close()
    return [(True, "".join(parser.lines))]


def fields(card: Alert, lines: list[str], *, heading: bool = False) -> None:
    plain = []
    for line in lines:
        if (
            not line
            or len(line) > 250
            or NOISE.match(line)
            or "@" in line
            or "http" in line.lower()
        ):
            continue
        if match := LABEL.match(line):
            name, value = match.groups()
            name = name.lower()
            if name == "company":
                name = "employer"
            _assign(card, name, value)
        elif any(c.isalpha() for c in line):
            plain.append(line)
    if not card.title and plain and not card.invalid_reason:
        first = plain.pop(0)
        parts = re.split(r" at |\s+[·•]\s+", first, maxsplit=2, flags=re.IGNORECASE)
        if heading and len(parts) == 2 and re.search(r"[·•]", first):
            # A lone company/location line beneath a section heading cannot
            # establish a title. Keep the URL for other representations.
            card.invalid_reason = "section heading without a card title"
            return
        _assign(card, "title", parts[0])
        if len(parts) > 1:
            company, sep, location = parts[1].partition(" in ")
            _assign(card, "employer", company)
            if sep:
                _assign(card, "location", location)
        if len(parts) > 2:
            _assign(card, "location", parts[2])
    if not card.title or not plain:
        return
    if len(plain) > 1 and WORKPLACE.fullmatch(plain[-1]):
        _assign(card, "location", plain.pop())
    pair = re.split(r"\s*[·•]\s*", plain[0], maxsplit=2)
    if len(pair) >= 2:
        if WORKPLACE.fullmatch(pair[1]) and (card.employer or "," in pair[0]):
            _assign(card, "location", pair[0])
        else:
            _assign(card, "employer", pair[0])
        for value in pair[1:]:
            _assign(card, "location", value)
    elif len(plain) == 2 and all(len(v) < 100 and ":" not in v for v in plain):
        _assign(card, "employer", plain[0])
        _assign(card, "location", plain[1])
    elif len(plain) == 1:
        value = plain[0]
        if WORKPLACE.search(value) or re.search(
            r"(?i:\bunited states\b)|, [A-Z]{2}$", value
        ):
            _assign(card, "location", value)
        elif card.location or re.search(r"(?i)\b(inc|corp|llc|ltd|gmbh)\.?$", value):
            _assign(card, "employer", value)


def extract(payload: Row, platform: str, key: str, date: str) -> list[Alert]:
    results: dict[str, Alert] = {}
    for html, body in sorted(bodies(payload, platform), key=lambda item: not item[0]):
        # Separate blocks first. In a run without separators, use only the
        # orientation anchored by the outer edges. Never reuse an inner span.
        for block in re.split(
            r"(?m)^[^\w\n]{3,}$|^_{3,}$|\n[ \t]*\n"
            if not html
            else r"(?m)^[^\w\n]{3,}$|^_{3,}$",
            body.replace("\r", ""),
        ):
            urls: list[str] = []
            trailing: set[int] = set()
            spans: list[list[str]] = [[]]
            heading = False
            for raw in block.splitlines():
                line = " ".join(raw.split())
                if HEADING.match(line) and not LINK.search(line):
                    heading = True
                    continue
                if not line or BOUNDARY.fullmatch(line):
                    continue
                for match in LINK.finditer(line):
                    before = line[: match.start()].strip(" :-<(")
                    if HEADING.match(before):
                        spans[-1].append("Title: " + before)
                    elif before and not NOISE.match(before) and not LINK.search(before):
                        spans[-1].append(before)
                    if re.fullmatch(r"(?i)view job|apply now|details", before):
                        trailing.add(len(urls))
                    urls.append(posting(match.group().rstrip(".,)"), platform))
                    spans.append([])
                if not LINK.search(line) and not NOISE.match(line):
                    spans[-1].append(line)
            for i, url in enumerate(urls):
                if not url or (url not in results and len(results) >= 40):
                    continue
                card = Alert(key, date, platform, url, parser=PARSER)
                if i in trailing or (spans[0] and (not spans[-1] or i == 0)):
                    lines = spans[i]
                    # Only explicitly identified metadata may follow a title-first URL.
                    if len(urls) == 1 and lines and i not in trailing:
                        lines = lines + [
                            v
                            for v in spans[1]
                            if LABEL.match(v) or re.search(r"[·•]", v)
                        ]
                    fields(card, lines, heading=heading)
                elif i + 1 not in trailing and (
                    html
                    or i == len(urls) - 1
                    or (not spans[0] and (spans[-1] or urls[i + 1] == url))
                ):
                    fields(card, spans[i + 1], heading=heading)
                if heading and not card.title:
                    card.invalid_reason = "section heading"
                results[url] = combine([results[url], card]) if url in results else card
    return list(results.values())


def rules(path: Path) -> tuple[int, dict[str, str], list[str]]:
    data = tomllib.loads(path.read_text())
    addresses = {}
    for platform, senders in data["senders"].items():
        for sender in senders:
            if not re.fullmatch(r"[a-z0-9._+-]+@[a-z0-9.-]+", sender) or not domain(
                sender.split("@")[1], DOMAINS[platform]
            ):
                raise ValueError("Invalid alert sender")
            addresses[sender] = platform
    subjects = data["subjects"]
    if (
        not addresses
        or not subjects
        or any(not re.fullmatch("[a-z ]{5,60}", s) for s in subjects)
    ):
        raise ValueError("Invalid alert rules")
    return max(1, min(int(data["days"]), 30)), addresses, subjects


def authenticated(payload: Row, addresses: dict[str, str], subjects: list[str]) -> str:
    headers: dict[str, list[str]] = {}
    for h in payload["headers"]:
        headers.setdefault(h["name"].lower(), []).append(h["value"])
    if any(
        len(headers.get(k, [])) != 1
        for k in ("from", "subject", "authentication-results")
    ):
        return ""
    addresses_seen = getaddresses(headers["from"])
    if len(addresses_seen) != 1:
        return ""
    sender = addresses_seen[0][1].lower()
    platform = addresses.get(sender, "")
    subject = str(make_header(decode_header(headers["subject"][0]))).lower()
    if (
        not platform
        or not any(re.search(r"\b" + re.escape(s) + r"s?\b", subject) for s in subjects)
        or re.search(
            r"^(re|fw|fwd):|security|password|newsletter|verification|sign.in|account|promoti|unsubscribe|marketing|application update|settings|activate|confirm|preferences|invitation|reset|welcome",
            subject,
        )
    ):
        return ""
    auth = headers["authentication-results"][0].lower().strip()
    if not auth.startswith("mx.google.com;"):
        return ""
    aligned = re.search(
        r"(?:^|;)\s*dmarc=pass\b[^;]*?\bheader\.from=([\w.-]+)(?=\s|;|$)", auth
    )
    return platform if aligned and aligned[1] == sender.split("@")[1] else ""


def scan(
    home: Path, seen: set[str], config: Path = CONFIG, *, retry: tuple[str, ...] = ()
) -> tuple[dict[str, list[Alert]], int, int]:
    days, addresses, subjects = rules(config)
    query = (
        f"newer_than:{days}d -has:attachment -in:spam -in:trash -in:sent -in:drafts "
        + "{"
        + " ".join("from:" + a for a in addresses)
        + "} {"
        + " ".join(f'subject:"{s}"' for s in subjects)
        + "}"
    )
    token = gmail_auth.access(home)
    deadline = time.monotonic() + 15
    done: dict[str, list[Alert]] = {}
    examined = errors = 0
    with httpx.Client(timeout=4, follow_redirects=False, trust_env=False) as client:

        def get(identifier: str = "", **params: Any) -> Row:
            nonlocal token
            if identifier and not re.fullmatch("[a-zA-Z0-9_-]{1,100}", identifier):
                raise ValueError("Invalid message ID")
            for attempt in range(2):
                if not gmail_auth.connected(home):
                    raise gmail_auth.AuthorizationError("Gmail disconnected.")
                response = client.get(
                    API + ("/" + identifier if identifier else ""),
                    params=params,
                    headers={"Authorization": "Bearer " + token},
                )
                if response.status_code == 401 and not attempt:
                    token = gmail_auth.access(home)
                    continue
                if response.status_code != 200 or len(response.content) > 4_000_000:
                    raise ValueError("Gmail read failed")
                result: Row = response.json()
                if identifier and result["id"] != identifier:
                    raise ValueError("Message mismatch")
                return result
            raise ValueError("Gmail unavailable")

        page = ""
        for index in range(-1, 3):
            batch: Row = (
                {"messages": [{"id": k} for k in retry]}
                if index == -1
                else get(
                    q=query,
                    maxResults=100,
                    fields="messages(id),nextPageToken",
                    **({"pageToken": page} if page else {}),
                )
            )
            for row in batch.get("messages", []):
                key = row["id"]
                if key in seen or key in done or not key:
                    continue
                if examined >= 20 or time.monotonic() >= deadline:
                    return done, examined, errors
                examined += 1
                seen.add(key)
                try:
                    meta = get(
                        key,
                        format="metadata",
                        metadataHeaders=["From", "Subject", "Authentication-Results"],
                        fields="id,internalDate,sizeEstimate,payload(headers)",
                    )
                    platform = authenticated(meta["payload"], addresses, subjects)
                    stamp = int(meta["internalDate"]) / 1000
                    if (
                        not platform
                        or not 0 <= time.time() - stamp <= days * 86400
                        or meta["sizeEstimate"] > 2_000_000
                    ):
                        if key in retry:
                            done[key] = []
                        continue
                    date = datetime.fromtimestamp(stamp, UTC).isoformat()
                    full = get(
                        key,
                        format="full",
                        fields="id,payload(mimeType,filename,body/data,parts)",
                    )
                    cards = extract(full["payload"], platform, key, date)
                    done[key] = cards

                except (
                    ValueError,
                    KeyError,
                    TypeError,
                    OverflowError,
                    LookupError,
                    httpx.HTTPError,
                ):
                    errors += 1
            page = batch.get("nextPageToken", "")
            if index >= 0 and not page:
                break
    return done, examined, errors
