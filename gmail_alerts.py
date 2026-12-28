"""Bounded, read-only alert intake. Never request URLs from messages."""

import base64
import re
import time
import tomllib
import unicodedata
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
from gmail_coverage import Coverage
from job_scout.expansion.alerts import marketplace
from job_scout.expansion.intake import resolve
from job_scout.posting_identity import glassdoor_listing, name, role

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
    employment_type: str = ""
    ef_version: int = 0
    indeed_version: int = 0
    glassdoor_version: int = 0
    glassdoor_recovered: bool = False
    linkedin_version: int = 0
    handshake_version: int = 0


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
    if platform == "handshake" and p.path.startswith("/c/"):
        # Only the row-scoped decoder may interpret tracking wrappers.
        return ""
    if platform == "glassdoor":
        return glassdoor_listing(link)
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
    ids = query.get("jk", [])
    if (
        platform == "indeed"
        and len(ids) == 1
        and re.fullmatch("[a-zA-Z0-9_-]{4,80}", ids[0])
    ):
        return f"https://www.indeed.com/viewjob?jk={ids[0]}"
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

        if card.platform == "linkedin" and card.linkedin_version:
            from gmail_linkedin import compatible_place

            merged = compatible_place(previous, value)
            if merged:
                card.location = merged
                return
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
        first.message,
        first.date,
        first.platform,
        first.url,
        parser=first.parser,
        handshake_version=max(c.handshake_version for c in cards),
        linkedin_version=max(c.linkedin_version for c in cards),
        ef_version=first.ef_version,
        glassdoor_version=first.glassdoor_version,
        glassdoor_recovered=first.glassdoor_recovered,
        indeed_version=max(c.indeed_version for c in cards),
    )
    for card in cards:
        result.conflict |= card.conflict
        if card.invalid_reason and not result.title:
            result.invalid_reason = card.invalid_reason
        for key in (
            "title",
            "employer",
            "location",
            "salary",
            "seniority",
            "snippet",
            "employment_type",
        ):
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
    return [
        (
            True,
            raw
            if platform in {"indeed", "glassdoor", "linkedin", "handshake"}
            else _flatten(raw, platform),
        )
    ]


def _flatten(raw: str, platform: str) -> str:
    parser = Links(platform)
    parser.feed(raw)
    parser.close()
    return "".join(parser.lines)


def fields(card: Alert, lines: list[str], *, heading: bool = False) -> None:
    plain = []
    if card.platform == "linkedin":
        from gmail_linkedin import TYPE
    for line in lines:
        if (
            not line
            or len(line) > 250
            or NOISE.match(line)
            or "@" in line
            or "http" in line.lower()
        ):
            continue
        if card.platform == "linkedin" and TYPE.fullmatch(line):
            _assign(card, "employment_type", line)
        elif match := LABEL.match(line):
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
    return _extract(bodies(payload, platform), platform, key, date)


def _extract(
    parts: list[tuple[bool, str]], platform: str, key: str, date: str
) -> list[Alert]:
    if platform == "handshake":
        from gmail_handshake import extract_cards as handshake_cards

        return handshake_cards(parts, key, date)
    if platform == "linkedin":
        from gmail_linkedin import extract_cards as linkedin_cards

        return linkedin_cards(parts, key, date)
    if platform == "glassdoor":
        from gmail_glassdoor import extract_cards

        return extract_cards(parts, key, date)
    if platform == "indeed":
        from gmail_indeed import PREFIX, VERSION, Cards

        parser = Cards(key, date)
        flat = []
        for html, body in parts:
            if html:
                parser.feed(body)
                parser.finish()
                parser.close()
                body = _flatten(body, platform)
            flat.append((html, body))
        # Structured headings own their URLs, even when a field is absent.
        for extra in _generic(flat, platform, key, date):
            if extra.url.startswith(PREFIX):
                extra.indeed_version = VERSION
            if len(parser.cards) < 40:
                parser.cards.setdefault(extra.url, extra)
        return list(parser.cards.values())
    if platform == "efinancialcareers":
        from gmail_efinancial import extract_cards, identifier

        anchored = extract_cards(parts, key, date)
        if anchored:
            grouped = {identifier(c.url): c for c in anchored}
            for extra in _generic(parts, platform, key, date):
                number = identifier(extra.url)
                if number in grouped:
                    continue
                if len(grouped) < 40:
                    grouped[number or extra.url] = extra
            return list(grouped.values())
    return _generic(parts, platform, key, date)


def _generic(
    parts: list[tuple[bool, str]], platform: str, key: str, date: str
) -> list[Alert]:
    results: dict[str, Alert] = {}
    for html, body in sorted(parts, key=lambda item: not item[0]):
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


# Apply exclusions to the whole decoded subject, even when it also quotes
# a job alert. Provider templates never authorize a sender or substitute for DMARC.
NON_ALERT = re.compile(
    r"security|password|newsletter|verification|sign.in|account|promoti|unsubscribe|"
    r"marketing|settings|activate|confirm|preferences|invitation|reset|welcome|"
    r"\b(?:your application|application (?:for|to|received|status|update|outcome|submitted|successful|decision)|applied to|you applied|applying|"
    r"interviews?|assessments?|rejected|rejection|unsuccessful|not selected|"
    r"not moving forward|not proceeding|unfortunately|regret|other candidates|"
    r"position (?:has been )?(?:filled|closed)|status update|update on|"
    r"messages?|inmail|recruiters?|recruiting you|reached out|contacted you|"
    r"wants to (?:connect|chat|talk|hear)|connect with|connections?|networking|"
    r"invited|profile views?|viewed your|sent you|follow up|invites? you|"
    r"someone|sent a|wrote to you|replied|mentioned you|new follower|reminder|posted on|shared a post|your network|friend request|contact request|"
    r"reach out|reaching out|let s (?:connect|talk|chat)|opportunity to connect|"
    r"thank you for your interest|no longer (?:considering|accepting)|"
    r"decided to|moved forward with|not be moving|declined|not moving ahead|"
    r"privacy policy|terms of service|subscription|billing|manage alerts|change your|"
    r"discounts?|save \d+|limited time|deals?|offers?|join us|weekly digest|"
    r"news|headlines|editorial|weekly roundup|market update|career advice|"
    r"webinars?|events?|sponsored|premium|sale|free trial|upgrade|"
    r"survey|verify|log in|login|sign in|passcode|one time code)\b"
)

TEMPLATES = {
    "linkedin": (
        r"(?:\w+ ){1,16}at .+",
        r".+ (?:is |are )?hiring for .+",
    ),
    "indeed": (
        r".*\b\d+ (?:more |additional )(?:new )?(?:\w+ ){0,8}jobs?\b.*",
        r".+ in .+ at .+",
        r".+ jobs? (?:in|near) .+",
        r".*\bjob recommendations?\b.*",
    ),
    "glassdoor": (
        r".+ (?:is |are )?hiring in .+",
        r".+ at .+ (?:fit|match)(?: for you| apply now)?",
        r".+ at .+ and (?:\d+ )?more jobs?(?: .+)?",
        r"just in at .+ this week .+ and more",
    ),
    "efinancialcareers": (
        r".*\blatest jobs (?:picked for you|matching your profile)\b.*",
        r".*\byour best job now\b.*",
        r".*\brecommended job\b.*",
    ),
    "handshake": (
        r".*\btop (?:matches|picks|match|candidate) for .+",
        r"new .+ at .+",
        r".*\b(?:recommended|suggested|new) (?:positions|roles|opportunities) for you\b.*",
    ),
}


def alert_subject(platform: str, raw: str, subjects: list[str]) -> bool:
    decoded = unicodedata.normalize(
        "NFKC", str(make_header(decode_header(raw)))
    ).casefold()
    decoded = re.sub(r"[\u200b-\u200f\ufeff]", "", decoded).strip()
    text = re.sub(r"[\W_]+", " ", decoded).strip()
    if not text or re.match(r"^(?:re|fw|fwd)\s*:", decoded) or NON_ALERT.search(text):
        return False
    if any(re.search(r"\b" + re.escape(s) + r"s?\b", text) for s in subjects):
        return True
    # Bound free-form template matching on untrusted headers.
    if len(text) > 300:
        return False
    if any(re.fullmatch(pattern, text) for pattern in TEMPLATES.get(platform, ())):
        return True
    if platform == "handshake" and text.endswith(" and more"):
        # Quoted search followed by a role and a list of alternatives.
        roles = re.fullmatch(r'["“][^"”\n]{1,100}["”]\s*:\s*(.+?)\s+and more', decoded)
        if roles and re.search(
            r"\b(?:analyst|researcher|scientist|engineer|developer|trader|intern|technician|consultant)\b",
            roles[1],
        ):
            return True
        return bool(re.search(r"\w\s*[,;•|·]\s*\w", decoded))
    # Some LinkedIn alerts contain just a short occupational title. Avoid
    # treating arbitrary subject lines from these addresses as recommendations.
    if re.search(
        r"\b(?:you|your|our|we|someone|today|this|the|please|order|member|register|discover|click|notification)\b",
        text,
    ):
        return False
    return platform == "linkedin" and bool(
        re.fullmatch(
            r"(?:[\w+#]+ ){0,8}\w{3,}(?:ist|ian|eer|er|yst|or)(?: (?:phd|ph d|i{1,3}|iv|\d+))?",
            text,
        )
    )


def authenticated(payload: Row, addresses: dict[str, str], subjects: list[str]) -> str:
    provider, rejection = validation(payload, addresses, subjects)
    return "" if rejection else provider


def _handshake_aligned(auth: str, sender: str) -> bool:
    """Accept Google's organizational DMARC result only with exact subdomain proof."""
    host = sender.partition("@")[2]
    # Ignore Google's explanatory comments. Reject ambiguous or nested syntax.
    clean = re.sub(r"\([^();]*\)", " ", auth)
    if "(" in clean or ")" in clean:
        return False
    parts = [part.strip() for part in clean.split(";")[1:]]
    dmarc = [part for part in parts if re.match(r"dmarc\b", part)]
    if len(dmarc) != 1 or len(re.findall(r"\bheader\.from\b", clean)) != 1:
        return False
    result = re.fullmatch(r"dmarc=pass\s+header\.from=([a-z0-9.-]+)", dmarc[0])
    if not result:
        return False
    spf = [part for part in parts if re.match(r"spf\b", part)]
    signatures = [part for part in parts if re.match(r"dkim\b", part)]
    if len(spf) > 1 or any(not part.startswith("spf=pass ") for part in spf):
        return False
    if any(not part.startswith("dkim=pass ") for part in signatures):
        return False
    if result[1] == host:
        return True
    if result[1] != "joinhandshake.com" or sender not in {
        "handshake@g.joinhandshake.com",
        "handshake@notifications.joinhandshake.com",
    }:
        return False
    domain_pattern = re.escape(host)
    return (
        len(spf) == 1
        and bool(
            re.fullmatch(r"spf=pass\s+smtp\.mailfrom=[^@\s]+@" + domain_pattern, spf[0])
        )
        and any(
            re.fullmatch(
                r"dkim=pass\s+header\.i=@"
                + domain_pattern
                + r"(?:\s+header\.[sb]=\S+)*",
                part,
            )
            for part in signatures
        )
    )


def validation(
    payload: Row, addresses: dict[str, str], subjects: list[str]
) -> tuple[str, str]:
    headers: dict[str, list[str]] = {}
    for h in payload["headers"]:
        headers.setdefault(h["name"].lower(), []).append(h["value"])
    if len(headers.get("from", [])) != 1:
        return "unknown", "sender"
    addresses_seen = getaddresses(headers["from"])
    if len(addresses_seen) != 1:
        return "unknown", "sender"
    sender = addresses_seen[0][1].lower()
    platform = addresses.get(sender, "")
    if not platform:
        host = sender.rpartition("@")[2]
        return next(
            (p for p, d in DOMAINS.items() if domain(host, d)), "unknown"
        ), "sender"
    if len(headers.get("subject", [])) != 1:
        return platform, "subject"
    if len(headers.get("authentication-results", [])) != 1:
        return platform, "authentication"
    if not alert_subject(platform, headers["subject"][0], subjects):
        return platform, "subject"
    auth = headers["authentication-results"][0].lower().strip()
    if not auth.startswith("mx.google.com;"):
        return platform, "authentication"
    if platform == "handshake":
        return platform, "" if _handshake_aligned(auth, sender) else "authentication"
    aligned = re.search(
        r"(?:^|;)\s*dmarc=pass\b[^;]*?\bheader\.from=([\w.-]+)(?=\s|;|$)", auth
    )
    return platform, "" if aligned and aligned[1] == sender.split("@")[
        1
    ] else "authentication"


def scan(
    home: Path,
    seen: set[str],
    config: Path = CONFIG,
    *,
    retry: tuple[str, ...] = (),
    coverage: Coverage | None = None,
    prior: dict[str, list[str]] | None = None,
) -> tuple[dict[str, list[Alert]], int, int]:
    stats = coverage or Coverage()
    prior = prior or {}
    stats.retries = len(retry)
    start = time.monotonic()
    days, addresses, subjects = rules(config)
    query = (
        f"newer_than:{days}d -has:attachment -in:spam -in:trash -in:sent -in:drafts "
        + "{"
        + " ".join("from:" + a for a in addresses)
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
                stats.requests += 1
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

        pending: set[str] = set()
        listed: set[str] = set()

        def finish() -> tuple[dict[str, list[Alert]], int, int]:
            for key in pending:
                provider = prior.get(stats.fingerprint(key), ["unknown"])[0]
                stats.add(provider, "candidates")
                stats.add(provider, "deferred")
            now = time.monotonic()
            stats.time_limit = now >= deadline
            stats.elapsed_ms = round((now - start) * 1000)
            return done, examined, errors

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
            if index >= 0:
                stats.pages += 1
                stats.more_pages = bool(batch.get("nextPageToken"))
            for item in batch.get("messages", []):
                identifier = item["id"]
                if not identifier or identifier in listed:
                    continue
                listed.add(identifier)
                if identifier in seen:
                    provider = prior.get(stats.fingerprint(identifier), ["unknown"])[0]
                    stats.add(provider, "candidates")
                    stats.add(provider, "skipped")
                else:
                    pending.add(identifier)
            for row in batch.get("messages", []):
                key = row["id"]
                if key in seen or key in done or not key:
                    continue
                if examined >= 20 or time.monotonic() >= deadline:
                    return finish()
                pending.discard(key)
                platform = "unknown"
                examined += 1
                seen.add(key)
                try:
                    meta = get(
                        key,
                        format="metadata",
                        metadataHeaders=["From", "Subject", "Authentication-Results"],
                        fields="id,internalDate,sizeEstimate,payload(headers)",
                    )
                    platform, rejection = validation(
                        meta["payload"], addresses, subjects
                    )
                    stamp = int(meta["internalDate"]) / 1000
                    if not rejection and not 0 <= time.time() - stamp <= days * 86400:
                        rejection = "outside_window"
                    if not rejection and meta["sizeEstimate"] > 2_000_000:
                        rejection = "oversize"
                    if rejection:
                        stats.observe(key, platform, rejection, prior)
                        if key in retry:
                            done[key] = []
                        continue
                    date = datetime.fromtimestamp(stamp, UTC).isoformat()
                    full = get(
                        key,
                        format="full",
                        fields="id,payload(mimeType,filename,body/data,parts)",
                    )
                    parts = bodies(full["payload"], platform)
                    cards = _extract(parts, platform, key, date)
                    outcome = (
                        "unsupported"
                        if not parts
                        else "no_urls"
                        if not cards
                        else "parsed"
                        if any(valid_title(c.title) and not c.conflict for c in cards)
                        else "invalid_cards"
                    )
                    stats.observe(key, platform, outcome, prior)
                    stats.add(platform, "references", len(cards))
                    done[key] = cards

                except (
                    ValueError,
                    KeyError,
                    TypeError,
                    OverflowError,
                    LookupError,
                    httpx.HTTPError,
                ):
                    stats.observe(key, platform, "errors", prior)
                    errors += 1
            page = batch.get("nextPageToken", "")
            if index >= 0 and not page:
                break
    return finish()
