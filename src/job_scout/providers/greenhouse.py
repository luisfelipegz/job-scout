"""Read the Greenhouse Job Board API without credentials."""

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
)


def _normalize(row: object, company: Company) -> JobPosting | None:
    if not isinstance(row, dict):
        return None
    post_id = row.get("id")
    title = text(row.get("title"))
    url = row.get("absolute_url")
    if type(post_id) is not int or post_id <= 0 or not title:
        return None
    if not isinstance(url, str) or not valid_url(url):
        return None
    location = row.get("location")
    departments = row.get("departments")
    names = []
    if isinstance(departments, list):
        for item in departments:
            if isinstance(item, dict) and (name := text(item.get("name"))):
                names.append(name)
    return JobPosting(
        source="greenhouse",
        board_id=company.board_id,
        job_id=str(post_id),
        company=company.name,
        title=title,
        requisition_id=text(row.get("requisition_id")),
        url=url,
        location=text(location.get("name")) if isinstance(location, dict) else None,
        department=", ".join(names) or None,
        description=description(row.get("content")),
        updated_at=date(row.get("updated_at")),
        published_at=date(row.get("first_published")),
    )


def fetch_jobs(company: Company, client: httpx.Client) -> FetchResult:
    url = f"https://boards-api.greenhouse.io/v1/boards/{company.board_id}/jobs"
    try:
        payload = request(client, url, {"content": "true"})
    except FetchError as exc:
        return failure(str(exc))
    if not isinstance(payload, dict) or not isinstance(payload.get("jobs"), list):
        return failure("Invalid jobs response.")
    rows = payload["jobs"]
    error = None
    meta = payload.get("meta", {})
    if not isinstance(meta, dict) or (
        "total" in meta
        and (type(meta["total"]) is not int or meta["total"] != len(rows))
    ):
        error = "Inconsistent posting count."
    return normalize_rows(rows, company, _normalize, error)
