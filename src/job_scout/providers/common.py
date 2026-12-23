import random
import re
import time
from collections.abc import Callable
from datetime import UTC, datetime
from html import unescape
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from job_scout.config import Company
from job_scout.models import FetchResult, JobPosting

from . import conditional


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


def text(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    return (
        " ".join("".join(c for c in value if c.isprintable() or c.isspace()).split())
        or None
    )


def description(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    parser = _Description()
    # Greenhouse may escape the entire HTML fragment, including its tags.
    if not re.search(r"<[a-zA-Z]", value):
        value = unescape(value)
    parser.feed(value)
    parser.close()
    return text("".join(parser.parts))


def date(value: object) -> datetime | None:
    if isinstance(value, str):
        try:
            stamp = datetime.fromisoformat(value)
            if stamp.tzinfo is not None:
                return stamp.astimezone(UTC)
        except (ValueError, OverflowError):
            pass
    return None


Provider = Callable[[Company, httpx.Client], FetchResult]


def valid_url(url: str) -> bool:
    if not isinstance(url, str) or not url.isprintable() or re.search(r"\s", url):
        return False
    try:
        link = urlsplit(url)
        if (
            link.scheme not in {"http", "https"}
            or not link.hostname
            or link.username is not None
        ):
            return False
    except ValueError:
        return False
    return True


def failure(message: str) -> FetchResult:
    return FetchResult((), "failed", 0, 0, (message,))


class FetchError(Exception):
    """Safe message suitable for the run summary."""


class DailyClient(httpx.Client):
    """Paced daily client with one additional transient retry."""

    cache: Path | None = None
    transferred: int = 0


def request(
    client: httpx.Client,
    url: str,
    params: dict[str, str] | None = None,
    *,
    xml: bool = False,
) -> object:
    attempts = 3 if isinstance(client, DailyClient) else 2
    for attempt in range(attempts):
        backoff = 2**attempt + random.uniform(0, 0.25)
        try:
            if isinstance(client, DailyClient) and client.cache:
                response = conditional.get(client, url, params, client.cache)
            else:
                response = client.get(url, params=params, timeout=10.0)
            if isinstance(client, DailyClient):
                client.transferred += response.num_bytes_downloaded
        except httpx.RequestError:
            if attempt + 1 == attempts:
                raise FetchError("Network request failed.")
            time.sleep(backoff)
            continue
        status = response.status_code
        if status == 200:
            try:
                payload = response.content if xml else response.json()
            except (ValueError, RecursionError):
                raise FetchError("Invalid JSON response.")
            return payload
        if status not in {429, 500, 502, 503, 504} or attempt + 1 == attempts:
            raise FetchError(f"HTTP {status}.")
        delay = response.headers.get("Retry-After", "1")
        # Defer to a later manual run for long or date-based retry instructions.
        if not re.fullmatch(r"[0-9]{1,2}", delay) or int(delay) > 10:
            raise FetchError(f"HTTP {status}. Retry deferred.")
        time.sleep(max(backoff, int(delay)))
    raise AssertionError("Unreachable")


def normalize_rows(
    rows: list[object],
    company: Company,
    normalize: Callable[[object, Company], JobPosting | None],
    error: str | None = None,
) -> FetchResult:
    jobs = tuple(job for row in rows if (job := normalize(row, company)) is not None)
    invalid = len(rows) - len(jobs)
    errors = [error] if error else []
    if invalid:
        errors.append("Skipped invalid postings.")
    return FetchResult(
        jobs, "partial" if errors else "complete", len(rows), invalid, tuple(errors)
    )


def workplace(value: object) -> str | None:
    label = text(value)
    if not label:
        return None
    return {
        "onsite": "on-site",
        "on-site": "on-site",
        "remote": "remote",
        "hybrid": "hybrid",
    }.get(label.lower())
