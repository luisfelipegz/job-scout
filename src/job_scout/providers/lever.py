"""Lever global public postings with offset pagination."""

import time

import httpx

from job_scout.config import Company
from job_scout.models import FetchResult, JobPosting

from .common import (
    FetchError,
    description,
    failure,
    normalize_rows,
    request,
    text,
    valid_url,
    workplace,
)

PAGE_SIZE = 100


def _normalize(row: object, company: Company) -> JobPosting | None:
    if not isinstance(row, dict):
        return None
    key, title, url = text(row.get("id")), text(row.get("text")), row.get("hostedUrl")
    if not key or not title or not isinstance(url, str) or not valid_url(url):
        return None
    categories = row.get("categories")
    if not isinstance(categories, dict):
        categories = {}
    parts = [text(row.get("descriptionPlain")) or description(row.get("description"))]
    lists = row.get("lists")
    if isinstance(lists, list):
        for section in lists:
            if isinstance(section, dict):
                parts.extend(
                    [text(section.get("text")), description(section.get("content"))]
                )
    parts.append(text(row.get("additionalPlain")) or description(row.get("additional")))
    return JobPosting(
        source="lever",
        employment_type=text(categories.get("commitment")),
        board_id=company.board_id,
        job_id=key,
        company=company.name,
        title=title,
        url=url,
        location=text(categories.get("location")),
        department=text(categories.get("department")) or text(categories.get("team")),
        workplace_type=workplace(row.get("workplaceType")),
        description=" ".join(p for p in parts if p) or None,
    )


def fetch_jobs(company: Company, client: httpx.Client) -> FetchResult:
    url = f"https://api.lever.co/v0/postings/{company.board_id}"
    rows: list[object] = []
    try:
        for page in range(100):
            if page:
                time.sleep(1)
            batch = request(
                client,
                url,
                {"mode": "json", "skip": str(len(rows)), "limit": str(PAGE_SIZE)},
            )
            if not isinstance(batch, list):
                raise FetchError("Invalid postings response.")
            if batch and rows and batch == rows[-len(batch) :]:
                raise FetchError("Repeated page.")
            rows.extend(batch)
            if len(batch) < PAGE_SIZE:
                result = normalize_rows(rows, company, _normalize)
                if page and len({j.job_id for j in result.jobs}) != len(result.jobs):
                    return normalize_rows(
                        rows, company, _normalize, "Overlapping pages."
                    )
                return result
        raise FetchError("Pagination limit reached.")
    except FetchError as exc:
        if not rows:
            return failure(str(exc))
        return normalize_rows(rows, company, _normalize, str(exc))
