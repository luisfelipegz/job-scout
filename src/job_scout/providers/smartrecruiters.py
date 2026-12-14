"""US public index and selected active details. No publication-date inference."""

import re
import time
from dataclasses import replace
from typing import Any
from urllib.parse import urlsplit

import httpx

from job_scout.config import Company
from job_scout.models import FetchResult, JobPosting
from job_scout.providers.common import DailyClient, FetchError, request, text

MAX_PAGES = 30
MAX_DETAILS = 100
QUERIES = {
    "quantitative": [
        "quantitative researcher",
        "quantitative analyst",
        "systematic researcher",
        "quantitative trader",
        "quantitative finance",
    ],
    "statistics": [
        "data scientist",
        "applied statistician",
        "research data scientist",
        "statistical scientist",
        "decision scientist",
        "biostatistician",
        "statistician",
        "data science",
    ],
    "ml": [
        "AI research scientist",
        "applied scientist",
        "machine learning",
        "ML scientist",
        "ML research engineer",
        "computer vision",
        "deep learning",
    ],
    "research": [
        "research scientist",
        "computational scientist",
        "experimental research scientist",
        "applied researcher",
        "research engineer",
        "research fellow",
        "research associate",
        "postdoctoral researcher",
    ],
    "physics": [
        "research physicist",
        "computational physicist",
        "experimental physicist",
        "detector scientist",
        "physicist",
        "physics",
        "optical scientist",
        "photonics",
    ],
    "instrumentation": [
        "semiconductor research engineer",
        "device characterization",
        "reliability engineer",
        "experimental device scientist",
        "instrumentation",
        "radiation effects",
        "wafer",
        "metrology",
        "semiconductor",
        "process integration",
        "characterization engineer",
    ],
    "modeling": [
        "simulation scientist",
        "computational scientist",
        "numerical modeling",
        "scientific simulation",
        "computational research scientist",
        "simulation",
        "modeling",
        "numerical methods",
        "optimization",
    ],
    "scientific_software": [
        "scientific software",
        "research software",
        "scientific computing",
        "high performance computing",
        "research engineer",
        "computational science",
        "HPC",
    ],
}


def detail(company: Company, key: str, raw: object) -> JobPosting | None:
    from job_scout.expansion.sources import SMART, normalize

    if not isinstance(raw, dict) or str(raw.get("id")) != key:
        raise ValueError("Mismatched posting ID")
    item = normalize(SMART, company.board_id, raw)
    job = item.job
    link = urlsplit(job.url)
    parts = link.path.strip("/").split("/")
    if (
        link.scheme != "https"
        or link.netloc != "jobs.smartrecruiters.com"
        or len(parts) != 2
        or parts[0].casefold() != company.board_id.casefold()
        or not (parts[1] == key or parts[1].startswith(key + "-"))
    ):
        raise ValueError("Unexpected posting URL")
    if item.status == "closed":
        return None
    if (
        item.status != "active"
        or not job.description
        or raw["location"]["country"].lower() != "us"
    ):
        raise ValueError("Unverified public US detail")
    # Preserve office-specific restrictions without treating one office as all.
    rules = set(item.restrictions)
    if len(rules) > 1:
        raise ValueError("Conflicting office restrictions")
    policy = next(iter(rules), "")
    return replace(
        job,
        employment_type=item.employment or None,
        description=job.description + ("\n" + policy if policy else ""),
    )


def fetch_jobs(company: Company, client: httpx.Client) -> FetchResult:
    # The pilot also imports providers.common. Resolve shared helpers lazily.
    from job_scout.expansion.sources import BASE, candidates

    url = f"{BASE}/{company.board_id}/postings"
    rows: dict[str, dict[str, Any]] = {}
    jobs = []
    errors = []
    total = None

    def get(endpoint: str, params: dict[str, str] | None = None) -> object:
        if not isinstance(client, DailyClient):
            time.sleep(0.65)
        return request(client, endpoint, params)

    try:
        for _ in range(MAX_PAGES):
            page = get(url, {"country": "us", "limit": "100", "offset": str(len(rows))})
            if (
                not isinstance(page, dict)
                or page.get("offset") != len(rows)
                or not isinstance(page.get("content"), list)
            ):
                raise FetchError("Invalid index page")
            count = page.get("totalFound")
            if (
                type(count) is not int
                or count < 0
                or (total is not None and count != total)
            ):
                raise FetchError("Invalid or changing index total")
            total = count
            for row in page["content"]:
                key = str(row.get("id") or "")
                if (
                    not re.fullmatch(r"[A-Za-z0-9_-]+", key)
                    or key in rows
                    or not text(row.get("name"))
                    or row["company"]["identifier"].casefold()
                    != company.board_id.casefold()
                    or row.get("visibility") != "PUBLIC"
                    or row["location"]["country"].lower() != "us"
                ):
                    raise FetchError("Invalid or repeated index identity")
                rows[key] = row
            if len(rows) == total:
                break
            if len(rows) > total or not page["content"]:
                raise FetchError("Incomplete index")
        else:
            raise FetchError("Index limit reached")
    except (FetchError, KeyError, TypeError, AttributeError) as exc:
        return FetchResult(
            (),
            "failed",
            0,
            0,
            (str(exc) if isinstance(exc, FetchError) else "Malformed index",),
        )
    keys = list(
        dict.fromkeys(
            [key for key in rows if key in company.tracked_ids]
            + candidates(list(rows.values()), QUERIES)
        )
    )
    if len(keys) > MAX_DETAILS:
        # Rotate the entire overflow pool by UTC day. A permanent first-page
        # cap would starve later candidates once tracked IDs fill the budget.
        keys.sort()
        start = (int(time.time() // 86400) * MAX_DETAILS) % len(keys)
        keys = keys[start:] + keys[:start]
        errors.append("Detail limit reached")
    invalid = 0
    for key in keys[:MAX_DETAILS]:
        try:
            job = detail(company, key, get(f"{url}/{key}"))
            if job:
                jobs.append(job)
        except FetchError as exc:
            errors.append(str(exc))
            invalid += 1
            if str(exc).startswith(
                ("HTTP 429", "HTTP 503", "Network", "HTTP 401", "HTTP 403")
            ):
                break
        except (ValueError, AttributeError, KeyError, TypeError):
            errors.append("Invalid posting detail")
            invalid += 1
    return FetchResult(
        tuple(jobs),
        "partial" if errors else "complete",
        len(jobs) + invalid,
        invalid,
        tuple(dict.fromkeys(errors)),
    )
