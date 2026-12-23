"""Verify candidate ownership signals, reuse fresh probes once and scope new boards."""

import gzip
import json
import re
import time
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from job_scout import storage
from job_scout.config import Company, load_companies
from job_scout.discovery import PATTERNS, tags
from job_scout.expansion.intake import ROOT, key, resolve, save
from job_scout.models import FetchResult

TITLE = re.compile(
    r"\b(quants?|research(?:ers?)?|physicists?|physics|scientists?|statistics|statistical|trader|strategist|machine learning|ml|ai|algorithm[s]?|numerical|silicon|reliability|validation|test engineer|semiconductor|signal processing|instrumentation|data scien\w*|data analy\w*|simulation|scientific|robotics|photonics|high.performance computing|quantitative|optimization|computational|modeling|modelling|materials)\b",
    re.IGNORECASE,
)


def scope(c: Company, result: FetchResult) -> FetchResult:
    if not c.focused:
        return result
    jobs = tuple(
        j
        for j in result.jobs
        if j.job_id in c.tracked_ids or TITLE.search(j.title) or tags(j)
    )
    if result.status == "complete" and (
        result.received_count != len(result.jobs) + result.invalid_count
        or len({j.job_id for j in result.jobs}) != len(result.jobs)
    ):
        result = replace(
            result,
            status="partial",
            errors=(*result.errors, "Inconsistent scope input"),
        )
    return replace(result, jobs=jobs, received_count=len(jobs) + result.invalid_count)


def read(path: Path) -> tuple[dict[str, Any], FetchResult]:
    with gzip.open(path, "rt") as f:
        data = json.load(f)
    feed = data.pop("feed")
    return data, FetchResult(
        tuple(storage.restore(json.dumps(r)) for r in feed["jobs"]),
        feed["status"],
        feed["received_count"],
        feed["invalid_count"],
        tuple(feed["errors"]),
    )


def cached(
    companies: list[Company], root: Path = ROOT
) -> Iterator[tuple[Company, FetchResult]]:
    for c in companies:
        data, feed = read(root / f"{c.provider}:{c.board_id.lower()}.json.gz")
        if (
            data["company"]["name"] != c.name
            or data["company"]["board_id"] != c.board_id
            or not 0 <= time.time() - data["at"] < 86400
            or feed.status != "complete"
            or not feed.jobs
        ):
            raise ValueError("Invalid or stale validation cache")
        yield c, scope(c, feed)


def identity(r: dict[str, Any], feed: FetchResult) -> tuple[str, str]:
    if feed.status != "complete":
        return " | ".join(feed.errors) or "partial", ""
    if not feed.jobs:
        return "empty", ""
    if len({key(n) for n in r["names"]}) > 1:
        return "conflicting names", ""
    p, b = r["provider"], r["board"].lower()
    if any(
        j.source != p or j.board_id.lower() != b or j.company != r["name"]
        for j in feed.jobs
    ):
        return "identity mismatch", ""
    if len({j.job_id for j in feed.jobs}) != len(feed.jobs):
        return "duplicate ids", ""
    for j in feed.jobs:
        u = urlsplit(j.url)
        if p == "workable" and u.netloc == "apply.workable.com":
            return "verified", f"https://apply.workable.com/{b}/"
        if p == "recruitee" and u.netloc == b + ".recruitee.com":
            return "verified", f"https://{u.netloc}/"
        if resolve(j.url) == (p, r["board"]):
            return "verified", f"https://{u.netloc}/{r['board']}"
    return "custom URL needs verification", ""


def select(
    records: dict[str, dict[str, Any]], config: Path, root: Path = ROOT
) -> list[Company]:
    prior = load_companies(config)
    names = {key(n) for c in prior for n in (c.name, *c.aliases)}
    boards = {(c.provider, c.board_id.lower()) for c in prior}
    domains = {
        r["domain"].lower().removeprefix("www.")
        for r in records.values()
        if r.get("domain") and (r["provider"], r["board"].lower()) in boards
    }
    chosen = []
    report = {}
    for id, r in records.items():
        p, b, n = r["provider"], r["board"], r["name"]
        if resolve(r["url"]) != (p, b) or id != f"{p}:{b.lower()}":
            raise ValueError("Invalid board provenance")
        path = root / (id + ".json.gz")
        item = report[id] = dict(
            r, confidence="unverified", active=None, last_success=None, careers=None
        )
        if (p, b.lower()) in boards:
            item["status"] = "monitored"
            if path.exists():
                data, feed = read(path)
                status, careers = identity(r, feed)
                item.update(
                    confidence=status,
                    careers=careers,
                    active=len(feed.jobs),
                    last_success=data["at"] if feed.status == "complete" else None,
                )
            continue
        if key(n) in names:
            item["status"] = "name collision"
            continue
        if not path.exists():
            item["status"] = "unprobed"
            continue
        data, feed = read(path)
        status, careers = identity(r, feed)
        item.update(
            status=status,
            active=len(feed.jobs),
            last_success=data["at"] if feed.status == "complete" else None,
            careers=careers,
        )
        if status != "verified":
            continue
        if time.time() - data["at"] >= 86400:
            item["status"] = "stale"
            continue
        domain = (r["domain"] or "").lower().removeprefix("www.")
        if domain and domain in domains:
            item["status"] = "domain collision"
            continue
        names.add(key(n))
        domains.add(domain)
        item.update(
            confidence="directory and active ATS",
            families=sorted(
                {k for j in feed.jobs for k, v in PATTERNS.items() if v.search(j.title)}
            ),
        )
        chosen.append(Company(n, b, p, focused=True))
    save(root / "registry.json", report)
    return chosen


def append(path: Path, companies: list[Company]) -> None:
    if not companies:
        return
    tmp = path.with_suffix(".pending")
    with tmp.open("w") as f:
        f.write(path.read_text())
        for c in companies:
            f.write(
                f'\n[[companies]]\nname = {json.dumps(c.name, ensure_ascii=False)}\nprovider = "{c.provider}"\nboard_id = "{c.board_id}"\nfocused = true\n'
            )
    load_companies(tmp)
    tmp.replace(path)
