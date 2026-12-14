"""Ashby public job board. Never display direct-link-only postings."""

import httpx

from job_scout.config import Company
from job_scout.models import FetchResult, JobPosting

from .common import (
    FetchError,
    date,
    description,
    failure,
    normalize_rows,
    request,
    text,
    valid_url,
    workplace,
)


def _normalize(row: object, company: Company) -> JobPosting | None:
    if not isinstance(row, dict) or row.get("isListed") is not True:
        return None
    key, title, url = text(row.get("id")), text(row.get("title")), row.get("jobUrl")
    if not key or not title or not isinstance(url, str) or not valid_url(url):
        return None
    return JobPosting(
        source="ashby",
        employment_type=text(row.get("employmentType")),
        board_id=company.board_id,
        job_id=key,
        company=company.name,
        title=title,
        url=url,
        location=text(row.get("location")),
        department=text(row.get("department")),
        workplace_type=workplace(row.get("workplaceType")),
        description=text(row.get("descriptionPlain"))
        or description(row.get("descriptionHtml")),
        published_at=date(row.get("publishedAt")),
    )


def fetch_jobs(company: Company, client: httpx.Client) -> FetchResult:
    url = f"https://api.ashbyhq.com/posting-api/job-board/{company.board_id}"
    try:
        payload = request(client, url)
    except FetchError as exc:
        return failure(str(exc))
    if not isinstance(payload, dict) or not isinstance(payload.get("jobs"), list):
        return failure("Invalid jobs response.")
    listed = [
        row
        for row in payload["jobs"]
        if not isinstance(row, dict) or row.get("isListed") is not False
    ]
    return normalize_rows(listed, company, _normalize)
