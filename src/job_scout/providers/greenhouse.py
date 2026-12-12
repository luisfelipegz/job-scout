"""Read the Greenhouse Job Board API without credentials."""

import re
import time
from datetime import UTC, datetime
from html import unescape
from html.parser import HTMLParser
from urllib.parse import urlsplit

import httpx

from job_scout.config import Company
from job_scout.models import FetchResult, JobPosting


class _Description(HTMLParser):
    """Preserve word boundaries across block elements and discard active content."""

    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self.hidden = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"script", "style"}:
            self.hidden = True
        elif tag in {
            "br",
            "p",
            "div",
            "li",
            "tr",
            "td",
            "h1",
            "h2",
            "h3",
            "h4",
            "section",
        }:
            self.parts.append(" ")

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style"}:
            self.hidden = False
        elif tag not in {"span", "b", "strong", "em", "i", "a", "code"}:
            self.parts.append(" ")

    def handle_data(self, data: str) -> None:
        if not self.hidden:
            self.parts.append(data)


def _text(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    return (
        " ".join("".join(c for c in value if c.isprintable() or c.isspace()).split())
        or None
    )


def _description(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    parser = _Description()
    # Greenhouse may escape the entire HTML fragment, including its tags.
    if not re.search(r"<[a-zA-Z]", value):
        value = unescape(value)
    parser.feed(value)
    parser.close()
    return _text("".join(parser.parts))


def _date(value: object) -> datetime | None:
    if isinstance(value, str):
        try:
            stamp = datetime.fromisoformat(value)
            if stamp.tzinfo is not None:
                return stamp.astimezone(UTC)
        except (ValueError, OverflowError):
            pass
    return None


def _normalize(row: object, company: Company) -> JobPosting | None:
    if not isinstance(row, dict):
        return None
    post_id = row.get("id")
    title = _text(row.get("title"))
    url = row.get("absolute_url")
    if type(post_id) is not int or post_id <= 0 or not title:
        return None
    if not isinstance(url, str) or not url.isprintable() or re.search(r"\s", url):
        return None
    try:
        link = urlsplit(url)
        if (
            link.scheme not in {"http", "https"}
            or not link.hostname
            or link.username is not None
        ):
            return None
    except ValueError:
        return None
    location = row.get("location")
    departments = row.get("departments")
    names = []
    if isinstance(departments, list):
        for item in departments:
            if isinstance(item, dict) and (name := _text(item.get("name"))):
                names.append(name)
    return JobPosting(
        source="greenhouse",
        board_id=company.board_id,
        job_id=str(post_id),
        company=company.name,
        title=title,
        url=url,
        location=_text(location.get("name")) if isinstance(location, dict) else None,
        department=", ".join(names) or None,
        description=_description(row.get("content")),
        updated_at=_date(row.get("updated_at")),
        published_at=_date(row.get("first_published")),
    )


def _failure(message: str) -> FetchResult:
    return FetchResult((), "failed", 0, 0, (message,))


def _parse(payload: object, company: Company) -> FetchResult:
    if not isinstance(payload, dict) or not isinstance(payload.get("jobs"), list):
        return _failure("Invalid jobs response.")
    rows = payload["jobs"]
    jobs = tuple(job for row in rows if (job := _normalize(row, company)) is not None)
    invalid = len(rows) - len(jobs)
    errors = []
    if invalid:
        errors.append("Skipped invalid postings.")
    meta = payload.get("meta", {})
    if not isinstance(meta, dict) or (
        "total" in meta
        and (type(meta["total"]) is not int or meta["total"] != len(rows))
    ):
        errors.append("Inconsistent posting count.")
    return FetchResult(
        jobs, "partial" if errors else "complete", len(rows), invalid, tuple(errors)
    )


def fetch_jobs(company: Company, client: httpx.Client) -> FetchResult:
    """Fetch one board with a single bounded retry for transient failures."""
    url = f"https://boards-api.greenhouse.io/v1/boards/{company.board_id}/jobs"
    for attempt in range(2):
        try:
            response = client.get(url, params={"content": "true"}, timeout=10.0)
        except httpx.TransportError:
            if attempt:
                return _failure("Network request failed.")
            time.sleep(1)
            continue
        status = response.status_code
        if status == 200:
            try:
                payload = response.json()
            except (ValueError, RecursionError):
                return _failure("Invalid JSON response.")
            return _parse(payload, company)
        if status not in {429, 500, 502, 503, 504} or attempt:
            return _failure(f"HTTP {status}.")
        delay = response.headers.get("Retry-After", "1")
        # Defer to a later manual run for long or date-based retry instructions.
        if not re.fullmatch(r"[0-9]{1,2}", delay) or int(delay) > 10:
            return _failure(f"HTTP {status}. Retry deferred.")
        time.sleep(max(1, int(delay)))
    raise AssertionError("Unreachable")
