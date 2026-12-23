"""Read-only, sender-checked marketplace alerts. No tracking link requests."""

import imaplib
import os
import re
import ssl
from collections.abc import Iterator
from datetime import UTC
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from email.utils import parseaddr, parsedate_to_datetime
from hashlib import sha256
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlsplit

from .intake import resolve

DOMAINS = {"linkedin": "linkedin.com", "handshake": "joinhandshake.com"}
Row = dict[str, str]


def marketplace(url: str) -> tuple[str, str] | None:
    try:
        p = urlsplit(url)
    except ValueError:
        return None
    if p.scheme != "https" or p.hostname != p.netloc:
        return None
    for source, domain in DOMAINS.items():
        if p.netloc != domain and not p.netloc.endswith("." + domain):
            continue
        if source == "linkedin":
            m = re.fullmatch(r"/(?:comm/)?jobs/view/(?:[^/]+-)?(\d+)/?", p.path)
            if not m and p.path.startswith(("/jobs/search", "/jobs/collections")):
                ids = parse_qs(p.query).get("currentJobId", [])
                if len(ids) == 1 and ids[0].isdigit():
                    return source, ids[0]
        else:
            m = re.fullmatch(
                r"/(?:public/|stu/|edu/)?(?:jobs|job-search)/(\d+)/?", p.path
            )
        if m:
            return source, m[1]
    return None


class Lines(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self.skip = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in ("script", "style"):
            self.skip = True
        if tag in ("br", "p", "div", "li", "tr", "td", "h2", "h3"):
            self.parts.append("\n")
        if tag == "a":
            url = dict(attrs).get("href") or ""
            if marketplace(url) or resolve(url):
                self.parts.extend(["\n", url, "\n"])

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style"):
            self.skip = False
        if tag in ("a", "p", "div", "li", "tr", "td"):
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self.skip:
            self.parts.append(data)


def cards(body: str, source: str) -> list[Row]:
    result: dict[str, Row] = {}
    parts = re.split(r"(?=https://[^\s<>]+)", body)
    for index, part in enumerate(parts):
        match = re.match(r"https://[^\s<>]+", part)
        if not match:
            continue
        url = match[0].rstrip(".,)")
        ref = marketplace(url)
        if not ref or ref[0] != source:
            continue
        lines = [
            " ".join(x.split()) for x in part[match.end() :].splitlines() if x.strip()
        ]
        lines = [
            x
            for x in lines
            if not re.match(
                r"(?i)^(view job|apply now|save|easy apply|view details|promoted)$", x
            )
        ]
        if len(lines) < 2:
            continue
        title = lines[0]
        fields = re.split(r"\s*[·•∙]\s*", lines[1])
        company = fields[0]
        location = fields[1] if len(fields) > 1 else lines[2] if len(lines) > 2 else ""
        if (
            not company
            or len(company) > 120
            or len(title) > 180
            or title.startswith("http")
        ):
            continue
        row = {"company": company, "title": title, "url": url, "location": location}
        for line in lines[:8]:
            for label, field in [
                ("posted", "published"),
                ("published", "published"),
                ("work authorization", "authorization"),
                ("employment type", "employment"),
            ]:
                if line.lower().startswith(label + ":"):
                    row[field] = line.split(":", 1)[1].strip()
            for pattern, attr in [
                (r"\b(remote|hybrid|on.site)\b", "arrangement"),
                (r"\b(full.time|part.time|internship|contract)\b", "employment"),
            ]:
                found = re.search(pattern, line, re.IGNORECASE)
                if found:
                    row.setdefault(attr, found[0])
        if index + 1 < len(parts):
            direct = parts[index + 1].split()[0].rstrip(".,)")
            if resolve(direct):
                row["application_url"] = direct
        result.setdefault(ref[1], row)
    return list(result.values())


def decode(raw: bytes, authserv: str, received: str) -> tuple[str, str, list[Row]]:
    msg: EmailMessage = BytesParser(policy=policy.default).parsebytes(raw)
    if len(msg.get_all("From", [])) != 1 or not msg.get("Message-ID"):
        raise ValueError("invalid headers")
    domain = parseaddr(str(msg["From"]))[1].lower().split("@")[-1]
    auth = str(msg.get("Authentication-Results", "")).lower()
    source = next(
        (s for s, d in DOMAINS.items() if domain == d or domain.endswith("." + d)), ""
    )
    if (
        not source
        or not authserv
        or auth.partition(";")[0].strip() != authserv.lower()
        or not re.search(
            r"\bdmarc=pass\b[^;]*\bheader\.from=" + re.escape(domain) + r"(?=[;\s]|$)",
            auth,
        )
    ):
        raise ValueError("untrusted sender")
    part = msg.get_body(preferencelist=("html", "plain"))
    if not part:
        raise ValueError("missing body")
    body = str(part.get_content())
    if part.get_content_type() == "text/html":
        parser = Lines()
        parser.feed(body)
        body = "".join(parser.parts)
    rows = cards(body, source)
    if not rows:
        raise ValueError("no recognized listings")
    for r in rows:
        r.update(received=received, query="mail alert")
    return source, sha256((source + str(msg["Message-ID"])).encode()).hexdigest(), rows


def mailbox(source: str, seen: set[str]) -> Iterator[tuple[str, bytes, str]]:
    host = os.environ.get("SCOUT_IMAP_HOST", "imap.gmail.com")
    user = os.environ["SCOUT_IMAP_USER"]
    folder = os.environ.get("SCOUT_IMAP_FOLDER", "JobScout")
    if not re.fullmatch(r"[\w./-]+", folder):
        raise ValueError("folder")
    with imaplib.IMAP4_SSL(
        host, ssl_context=ssl.create_default_context(), timeout=30
    ) as client:
        if token := os.environ.get("SCOUT_IMAP_TOKEN"):
            client.authenticate(
                "XOAUTH2", lambda _: f"user={user}\1auth=Bearer {token}\1\1".encode()
            )
        else:
            client.login(user, os.environ["SCOUT_IMAP_PASSWORD"])
        if client.select(folder, readonly=True)[0] != "OK":
            raise ValueError("folder unavailable")
        validity = client.response("UIDVALIDITY")[1][0]
        if not validity:
            raise ValueError("missing mailbox identity")
        status, data = client.uid("search", "FROM", DOMAINS[source])
        if status != "OK":
            raise ValueError("search failed")
        for uid in data[0].split():
            marker = sha256(
                repr((host, user, folder, validity, uid)).encode()
            ).hexdigest()
            if marker in seen:
                continue
            status, parts = client.uid(
                "fetch", uid.decode(), "(INTERNALDATE BODY.PEEK[]<0.3000001>)"
            )
            if status != "OK" or not parts or not isinstance(parts[0], tuple):
                raise ValueError("fetch failed")
            header, raw = parts[0]
            date = re.search(rb'INTERNALDATE "([^"]+)"', header)
            if not date:
                raise ValueError("missing arrival")
            stamp = (
                parsedate_to_datetime(date[1].decode().replace("-", " ", 2))
                .astimezone(UTC)
                .isoformat()
            )
            yield marker, raw, stamp
