"""Conservative employer-feed verification. A missing page alone never proves closure."""

import re
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from urllib.parse import urljoin, urlsplit

import httpx

from job_scout.config import Company
from job_scout.models import JobPosting
from job_scout.retrieval import retrieve
from job_scout.storage import fingerprint, now


@dataclass(frozen=True)
class Check:
    state: str
    url: str
    checked: str
    detail: str

    @property
    def active(self) -> bool:
        return self.state in {"Active", "Updated URL"}


def same_id(job: JobPosting, url: str) -> bool:
    return job.job_id in re.split(r"[/#?=&]", url) or (
        job.source == "smartrecruiters" and "/" + job.job_id + "-" in url
    )


def classify(
    job: JobPosting,
    stored: str,
    checked: str,
    complete: bool,
    current: str | None,
    misses: int,
    code: int,
    destination: str = "",
    dest_code: int = 0,
    changed: bool = False,
) -> Check:
    detail = f"HTTP {code or 'unavailable'} / feed " + (
        "present" if current else "absent" if complete else "incomplete"
    )
    if not current:
        if (
            complete
            and misses >= 1
            and (
                code in (404, 410)
                or (code in (301, 302) and "error=true" in destination)
            )
        ):
            return Check("Confirmed closed", stored, checked, detail)
    elif not changed and same_id(job, current):
        if code == 200 and stored == current:
            return Check("Active", stored, checked, detail)
        if (
            dest_code == 200
            and same_id(job, destination)
            and destination.startswith("https://")
        ):
            return Check("Updated URL", destination, checked, detail)
    if changed:
        detail += " / requirements changed"
    if code in (0, 403, 429) or code >= 500:
        return Check("Temporarily unavailable", stored, checked, detail)
    return Check("Inconclusive", stored, checked, detail)


def inspect(
    rows: dict[int, tuple[JobPosting, str, int]], companies: list[Company]
) -> dict[int, Check]:
    groups: dict[tuple[str, str], set[str]] = defaultdict(set)
    for j, _, _ in rows.values():
        groups[j.source, j.board_id].add(j.job_id)
    boards = [
        replace(c, tracked_ids=frozenset(groups[c.provider, c.board_id]))
        for c in companies
        if (c.provider, c.board_id) in groups
    ]
    latest = {
        (c.provider, c.board_id): (
            f.status == "complete",
            {j.job_id: j for j in f.jobs},
        )
        for c, f in retrieve(boards)
    }
    hosts: dict[str, list[int]] = defaultdict(list)
    for k, (_, url, _) in rows.items():
        hosts[urlsplit(url).netloc].append(k)
    results = {}

    def check(ids: list[int]) -> None:
        with httpx.Client(timeout=12) as client:
            for k in ids:
                j, url, miss = rows[k]
                complete, board = latest.get((j.source, j.board_id), (False, {}))
                live = board.get(j.job_id)
                target = live.url if live else url
                # Do not request arbitrary tracker or custom domain URLs.
                trusted = {
                    "jobs.lever.co",
                    "job-boards.greenhouse.io",
                    "job-boards.eu.greenhouse.io",
                    "boards.greenhouse.io",
                    "jobs.ashbyhq.com",
                    "jobs.smartrecruiters.com",
                    "apply.workable.com",
                    "flatiron.com",
                    "nuro.ai",
                    "www.nuro.ai",
                    "www.tower-research.com",
                    "tower-research.com",
                    "ionq.com",
                }

                def allowed(
                    u: str, hosts: set[str] = trusted, board: str = j.board_id
                ) -> bool:
                    parts = urlsplit(u)
                    return parts.scheme == "https" and (
                        parts.netloc in hosts
                        or parts.netloc == board + ".recruitee.com"
                    )

                code = final = 0
                dest = ""
                try:
                    if allowed(target):
                        response = client.get(target)
                        code = response.status_code
                        time.sleep(1)
                        if code in {301, 302, 307, 308}:
                            dest = urljoin(target, response.headers.get("location", ""))
                            if allowed(dest) and same_id(j, dest):
                                final = client.get(dest).status_code
                                time.sleep(1)
                        elif target != url:
                            dest, final = target, code
                except httpx.HTTPError:
                    pass
                results[k] = classify(
                    j,
                    url,
                    now(),
                    complete,
                    live.url if live else None,
                    miss,
                    code,
                    dest,
                    final,
                    bool(live and fingerprint(live) != fingerprint(j)),
                )
                if code == 429 or final == 429:
                    break

    with ThreadPoolExecutor(max_workers=5) as pool:
        list(pool.map(check, hosts.values()))
    for k, (_, url, _) in rows.items():
        results.setdefault(
            k, Check("Temporarily unavailable", url, now(), "Rate limit")
        )
    return results
