"""Opt-in US source probes. Only cache public posting data, never request URLs."""

import json
import os
import re
import sqlite3
import threading
import time
import tomllib
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import zip_longest
from pathlib import Path
from typing import Any

import httpx

from job_scout.discovery import AREAS, NON_ROLE, PATTERNS
from job_scout.models import JobPosting
from job_scout.providers.common import description, text, valid_url

ROOT = Path("private/h1")
SMART = "smartrecruiters"
BASE = "https://api.smartrecruiters.com/v1/companies"
DATA = "https://api.adzuna.com/v1/api/jobs/us/search"
SCHEMA = """
CREATE TABLE IF NOT EXISTS attempts(day TEXT,source TEXT,key TEXT,status TEXT,at TEXT);
CREATE TABLE IF NOT EXISTS pages(day TEXT,source TEXT,key TEXT,payload TEXT,at TEXT,PRIMARY KEY(day,source,key));
CREATE TABLE IF NOT EXISTS identities(id INTEGER PRIMARY KEY,employer TEXT,title TEXT,req TEXT,original TEXT,body TEXT);
CREATE TABLE IF NOT EXISTS observations(day TEXT,source TEXT,board TEXT,external TEXT,job INTEGER REFERENCES identities,record TEXT,seen TEXT,PRIMARY KEY(day,source,board,external));
CREATE TABLE IF NOT EXISTS reports(day TEXT,job INTEGER REFERENCES identities,settings TEXT,result TEXT,PRIMARY KEY(day,job,settings));
CREATE INDEX IF NOT EXISTS by_company ON identities(employer);
CREATE INDEX IF NOT EXISTS history ON observations(source,board,external);
CREATE VIEW IF NOT EXISTS observed_dates AS
SELECT job, min(seen) AS first_observed, max(seen) AS last_observed,
max(CASE WHEN json_extract(record,'$.status') IN ('active','closed') THEN seen END) AS last_verified
FROM observations GROUP BY job;
"""


@dataclass(frozen=True)
class Listing:
    job: JobPosting
    status: str
    employment: str = ""
    level: str = ""
    release: str = ""
    indexed: str = ""
    offices: tuple[str, ...] = ()
    original: str = ""
    restrictions: tuple[str, ...] = ()


def config(path: Path) -> dict[str, Any]:
    with path.open("rb") as f:
        plan = tomllib.load(f)
    if set(plan["queries"]) != set(AREAS) or any(
        len(v) < 2 or not all(text(x) for x in v) for v in plan["queries"].values()
    ):
        raise ValueError("Supply multiple phrases for every discovery area")
    if not all(re.fullmatch(r"[\w-]+", b) for b in plan[SMART]["boards"]):
        raise ValueError("Invalid company identifier")
    for name, fields in (
        (SMART, {"boards", "workers", "interval", "budget", "details_per_board"}),
        ("adzuna", {"enabled", "interval", "budget", "metros", "pages"}),
    ):
        opts = plan[name]
        if (
            set(opts) != fields
            or not isinstance(opts["budget"], int)
            or opts["budget"] < 0
            or opts["interval"] <= 0
        ):
            raise ValueError(
                "Invalid provider options. Keep keys in environment variables."
            )
    if type(plan["adzuna"]["enabled"]) is not bool or len(
        set(plan[SMART]["boards"])
    ) != len(plan[SMART]["boards"]):
        raise ValueError("Invalid provider activation or duplicate boards")
    return plan


def candidates(items: list[dict[str, Any]], queries: dict[str, list[str]]) -> list[str]:
    """Round-robin title evidence before spending detail requests."""
    buckets = []
    for area, phrases in queries.items():
        match = re.compile(
            r"\b(?:" + "|".join(map(re.escape, phrases)) + r")\b", re.IGNORECASE
        )
        buckets.append(
            [
                str(i["id"])
                for i in items
                if i.get("id")
                and (name := text(i.get("name")))
                and not NON_ROLE.search(name)
                and (match.search(name) or PATTERNS[area].search(name))
            ]
        )
    return list(
        dict.fromkeys(
            k
            for group in zip_longest(*buckets)
            for k in group
            if k and re.fullmatch(r"[\w-]+", k)
        )
    )


class Requests:
    """One rate gate shared by workers. Persist attempts before I/O and pages after validation."""

    def __init__(
        self,
        db: sqlite3.Connection,
        client: httpx.Client,
        day: str,
        source: str,
        options: dict[str, Any],
    ):
        self.db, self.client, self.day, self.source = db, client, day, source
        self.lock = threading.Lock()
        self.remaining = (
            options["budget"]
            - db.execute(
                "SELECT count(*) FROM attempts WHERE day=? AND source=?", (day, source)
            ).fetchone()[0]
        )
        self.interval = max(0.01, options["interval"])
        self.next = 0.0
        self.stop = False

    def get(self, key: str, url: str, params: dict[str, str]) -> dict[str, Any] | None:
        identity = (self.day, self.source, key)
        with self.lock:
            hit = self.db.execute(
                "SELECT payload FROM pages WHERE day=? AND source=? AND key=?", identity
            ).fetchone()
            if hit:
                return json.loads(hit[0])  # type: ignore[no-any-return]
        for attempt in range(3):
            with self.lock:
                if self.remaining <= 0 or self.stop:
                    return None
                time.sleep(max(0, self.next - time.monotonic()))
                self.next = time.monotonic() + self.interval
                self.remaining -= 1
                stamp = datetime.now(UTC).isoformat()
                with self.db:
                    rid = self.db.execute(
                        "INSERT INTO attempts VALUES(?,?,?,'pending',?)",
                        (*identity, stamp),
                    ).lastrowid
            payload = None
            delay = 2**attempt
            try:
                r = self.client.get(url, params=params)
                status = str(r.status_code)
                if r.status_code == 200:
                    obj = r.json()
                    field = "results" if self.source == "adzuna" else "content"
                    if not isinstance(obj, dict) or (
                        "error" in obj and self.source == "adzuna"
                    ):
                        raise ValueError
                    if key.startswith("index/") and (
                        obj.get("offset") != int(key.rsplit("/", 1)[1])
                        or (
                            not obj.get("content")
                            and isinstance(obj.get("totalFound"), int)
                            and obj["totalFound"] > obj["offset"]
                        )
                    ):
                        raise ValueError
                    if key.startswith("detail/"):
                        if (
                            str(obj.get("id")) != key.split("/")[-1]
                            or not obj.get("name")
                            or not obj.get("postingUrl")
                        ):
                            raise ValueError
                        obj.pop("creator", None)
                    elif (
                        not isinstance(obj.get(field), list)
                        or not all(isinstance(x, dict) for x in obj[field])
                        or not isinstance(
                            obj.get("count" if field == "results" else "totalFound"),
                            int,
                        )
                    ):
                        raise ValueError
                    if self.source == "adzuna":
                        obj = {
                            "count": obj["count"],
                            "results": [
                                {
                                    k: v
                                    for k, v in r.items()
                                    if k
                                    in {
                                        "id",
                                        "title",
                                        "company",
                                        "redirect_url",
                                        "location",
                                        "description",
                                        "created",
                                        "contract_type",
                                    }
                                }
                                for r in obj["results"]
                            ],
                        }
                    payload = obj
                else:
                    retry = r.headers.get("Retry-After", "")
                    if retry:
                        delay = max(
                            delay,
                            int(retry) if retry.isdigit() and len(retry) < 8 else 3600,
                        )
            except httpx.HTTPError:
                status = "network"
            except ValueError:
                status = "invalid"
            with self.lock, self.db:
                self.db.execute(
                    "UPDATE attempts SET status=? WHERE rowid=?", (status, rid)
                )
                if payload is not None:
                    self.db.execute(
                        "INSERT OR IGNORE INTO pages VALUES(?,?,?,?,?)",
                        (*identity, json.dumps(payload), stamp),
                    )
                    return payload
                if status in ("401", "403") or delay > 60:
                    self.stop = True
                if status not in ("network", "429", "408", "500", "502", "503", "504"):
                    break
                self.next = max(self.next, time.monotonic() + delay)
        return None


def smart(req: Requests, plan: dict[str, Any]) -> None:
    opts = plan[SMART]

    def scan(board: str) -> None:
        url = f"{BASE}/{board}/postings"
        rows: list[dict[str, Any]] = []
        while True:
            page = req.get(
                f"index/{board}/{len(rows)}",
                url,
                {"country": "us", "limit": "100", "offset": str(len(rows))},
            )
            if page is None:
                break
            if not page["content"] or page.get("offset") != len(rows):
                break
            rows.extend(page["content"])
            if len(rows) >= page["totalFound"]:
                break
        # Prefer unseen details when refreshing a large board on a later day.
        with req.lock:
            prior = dict(
                req.db.execute(
                    "SELECT key,max(day) FROM pages WHERE source=? AND day<? AND key LIKE ? GROUP BY key",
                    (SMART, req.day, f"detail/{board}/%"),
                )
            )
        keys = candidates(rows, plan["queries"])
        keys.sort(key=lambda key: prior.get(f"detail/{board}/{key}", ""))
        for key in keys[: opts["details_per_board"]]:
            req.get(f"detail/{board}/{key}", url + "/" + key, {})

    with ThreadPoolExecutor(max_workers=min(4, opts["workers"])) as pool:
        list(pool.map(scan, opts["boards"]))


def adzuna(req: Requests, plan: dict[str, Any]) -> None:
    app, key = os.environ.get("ADZUNA_APP_ID"), os.environ.get("ADZUNA_APP_KEY")
    if not app or not key:
        raise ValueError("Adzuna credentials unavailable")
    opts = plan["adzuna"]
    # Interleave areas and rotate geography and synonyms across days.
    day = datetime.now(UTC).date().toordinal()
    phrases = [v[day % len(v) :] + v[: day % len(v)] for v in plan["queries"].values()]
    metros = opts["metros"]
    if metros:
        metros = metros[day % len(metros) :] + metros[: day % len(metros)]
    for n in range(max(map(len, phrases))):
        for city in ["", *metros]:
            for group in phrases:
                if n >= len(group):
                    continue
                term = group[n]
                for page in range(1, opts["pages"] + 1):
                    params = {
                        "app_id": app,
                        "app_key": key,
                        "what": term,
                        "results_per_page": "50",
                    }
                    if city:
                        params["where"] = city
                    result = req.get(
                        f"search/{city}/{term}/{page}", f"{DATA}/{page}", params
                    )
                    if (
                        not result
                        or not result["results"]
                        or page * 50 >= result["count"]
                    ):
                        break


def collect(plan: dict[str, Any]) -> None:
    ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    db = sqlite3.connect(ROOT / "sources.sqlite3", check_same_thread=False)
    try:
        db.executescript(SCHEMA)
        with httpx.Client(timeout=20) as client:
            day = datetime.now(UTC).date().isoformat()
            smart(Requests(db, client, day, SMART, plan[SMART]), plan)
            if plan["adzuna"]["enabled"]:
                adzuna(Requests(db, client, day, "adzuna", plan["adzuna"]), plan)
        print(
            db.execute(
                "SELECT source,status,count(*) FROM attempts WHERE day=? GROUP BY source,status",
                (day,),
            ).fetchall()
        )
    finally:
        db.close()


def place(raw: dict[str, Any]) -> str:
    return text(raw.get("fullLocation")) or ", ".join(
        str(raw[k]) for k in ("city", "region", "country") if raw.get(k)
    )


def normalize(source: str, board: str, obj: dict[str, Any]) -> Listing:
    key = str(obj.get("id") or "")
    name = text(
        obj.get("company", {}).get("name" if source == SMART else "display_name")
    )
    title = text(obj.get("name" if source == SMART else "title"))
    url = text(obj.get("postingUrl" if source == SMART else "redirect_url"))
    if not key or not name or not title or not url or not valid_url(url):
        raise ValueError("Incomplete posting identity")
    if source == "adzuna":
        job = JobPosting(
            source,
            board,
            key,
            name,
            title,
            url,
            text(obj.get("location", {}).get("display_name")),
            description(obj.get("description")),
        )
        return Listing(
            job,
            "unverified",
            text(obj.get("contract_type")) or "",
            indexed=obj.get("created", ""),
        )
    if (
        source != SMART
        or obj["company"]["identifier"].casefold() != board.casefold()
        or obj.get("visibility") != "PUBLIC"
    ):
        raise ValueError("Unexpected board or visibility")
    loc = obj.get("location") or {}
    records = [loc, *(obj.get("locations") or []), *(obj.get("offices") or [])]
    restrictions: dict[str, list[str]] = {}
    for record in records:
        if site := place(record):
            restrictions.setdefault(site, []).append(
                text(record.get("workAuthorization")) or ""
            )
    sites = tuple(restrictions)
    sections = obj.get("jobAd", {}).get("sections", {})
    body = "\n".join(
        description(sections.get(k, {}).get("text")) or ""
        for k in (
            "jobDescription",
            "qualifications",
            "additionalInformation",
            "companyDescription",
        )
    ).strip()
    mode = "remote" if loc.get("remote") else "hybrid" if loc.get("hybrid") else None
    job = JobPosting(
        source,
        board,
        key,
        name,
        title,
        url,
        " / ".join(sites),
        body or None,
        workplace_type=mode,
        requisition_id=text(obj.get("refNumber")),
    )
    status = (
        "active"
        if obj.get("active") is True
        else "closed"
        if obj.get("active") is False
        else "unverified"
    )
    return Listing(
        job,
        status,
        text((obj.get("typeOfEmployment") or {}).get("label")) or "",
        text((obj.get("experienceLevel") or {}).get("label")) or "",
        obj.get("releasedDate", ""),
        offices=sites,
        restrictions=tuple(
            " ".join(values).strip() for values in restrictions.values()
        ),
        original=url,
    )


def manual(row: dict[str, str]) -> Listing:
    """User-supplied records only. Never follow URLs or trust a manual requisition."""
    if not all(
        text(row.get(k)) for k in ("id", "company", "title", "url")
    ) or not valid_url(row["url"]):
        raise ValueError("Expected id, company, title and valid url")
    job = JobPosting(
        "manual",
        "links",
        row["id"],
        row["company"],
        row["title"],
        row["url"],
        row.get("location"),
        row.get("description"),
    )
    return Listing(job, "unverified")


def capabilities(plan: dict[str, Any]) -> dict[str, Any]:
    return {
        SMART: {
            "type": "public ATS",
            "location": "US",
            "filters": ["country", "local title and responsibility taxonomy"],
            "auth": "public",
            "payment": False,
            "pagination": "offset",
            "fields": "id, reference, title, company, locations, sections, employment, level, active",
            "publication": "release only",
            "original": True,
            "restrictions": "public published postings only",
            "enabled": True,
            **plan[SMART],
        },
        "adzuna": {
            "type": "aggregator",
            "location": "US",
            "filters": ["what", "where"],
            "auth": "app ID and key",
            "payment": "account dependent",
            "pagination": "page",
            "fields": "id, company, title, snippet, location, redirect",
            "publication": "index only",
            "original": False,
            "restrictions": "personal evaluation within account quota",
            **plan["adzuna"],
        },
        **{
            name: {
                "type": "existing public board",
                "location": "global",
                "filters": ["board"],
                "auth": "public",
                "payment": False,
                "pagination": "daily adapter",
                "fields": "JobPosting",
                "publication": "production freshness policy",
                "original": True,
                "restrictions": "configured employer registry",
                "enabled": True,
                "budget": "existing daily rate policy, read-only snapshot here",
            }
            for name in ("greenhouse", "ashby", "lever")
        },
        "manual": {
            "type": "user links",
            "location": "any",
            "filters": [],
            "auth": "none",
            "payment": False,
            "pagination": "none",
            "fields": "id, company, title, url, location, description",
            "publication": "unknown",
            "original": False,
            "restrictions": "no automated requests",
            "enabled": True,
            "budget": 0,
        },
    }
