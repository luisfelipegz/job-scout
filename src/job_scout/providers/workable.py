"""Public Workable account widget, the redirect target of /api/accounts."""

from dataclasses import replace
from urllib.parse import urlsplit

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
)


def normalize(row: object, company: Company) -> JobPosting | None:
    if not isinstance(row, dict):
        return None
    title, code, url = (
        text(row.get("title")),
        text(row.get("shortcode")),
        text(row.get("url")),
    )
    if not title or not code or not url or not valid_url(url):
        return None
    link = urlsplit(url)
    if (
        link.scheme != "https"
        or link.hostname not in {"apply.workable.com"}
        or link.path.rstrip("/").split("/")[-1] != code
    ):
        return None
    places = []
    locations = row.get("locations") or [row]
    if not isinstance(locations, list):
        return None
    for loc in locations:
        if not isinstance(loc, dict):
            return None
        label = ", ".join(
            v
            for v in (
                text(loc.get("city")),
                text(loc.get("region") or loc.get("state")),
                text(loc.get("country")),
            )
            if v
        )
        if label and label not in places:
            places.append(label)
    return JobPosting(
        "workable",
        company.board_id,
        code,
        company.name,
        title,
        url,
        "; ".join(places) or None,
        description(row.get("description")),
        text(row.get("department")),
        "remote" if row.get("telecommuting") is True else None,
        requisition_id=text(row.get("code")),
        employment_type=text(row.get("employment_type")),
    )


def fetch_jobs(company: Company, client: httpx.Client) -> FetchResult:
    try:
        data = request(
            client,
            f"https://apply.workable.com/api/v1/widget/accounts/{company.board_id}",
            {"details": "true"},
        )
    except FetchError as exc:
        return failure(str(exc))
    if (
        not isinstance(data, dict)
        or not isinstance(data.get("jobs"), list)
        or not text(data.get("name"))
    ):
        return failure("Invalid account response")
    rows = data["jobs"]
    partial = data.get("next") or data.get("total", len(rows)) != len(rows)
    result = normalize_rows(
        rows, company, normalize, "Incomplete widget" if partial else None
    )
    combined: dict[str, JobPosting] = {}
    for job in result.jobs:
        prev = combined.get(job.job_id)
        if prev:
            if replace(prev, location=job.location) != job:
                return failure("Conflicting requisition")
            places = dict.fromkeys(
                v
                for item in (prev, job)
                for v in (item.location or "").split("; ")
                if v
            )
            job = replace(job, location="; ".join(places) or None)
        combined[job.job_id] = job
    return replace(
        result,
        jobs=tuple(combined.values()),
        received_count=len(combined) + result.invalid_count,
    )
