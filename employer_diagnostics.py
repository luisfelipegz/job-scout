"""Read-only diagnostics for local employer vacancy evidence."""

import argparse
import hashlib
import json
import re
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from job_scout.employer_match import Confidence, Posting, Result, Vacancy, match
from job_scout.posting_identity import role, urls
from job_scout.registry import HOSTS
from lead_bank import Submissions, is_archived, selection

ROOT = Path(__file__).resolve().parent / "private"


def readonly(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)


def employer(company: str) -> str:
    return (role(company, "role") or ("", ""))[0]


def web_job(v: dict[str, Any]) -> Vacancy:
    return Vacancy(
        v["Employer"],
        v["Job title"],
        v.get("Location", ""),
        v.get("Application URL", ""),
        v.get("Source", ""),
        v.get("Source board ID", ""),
        v.get("Source job ID", ""),
        v.get("Source requisition ID", ""),
        published=v.get("Original publication", ""),
    )


def feed_job(j: dict[str, Any]) -> Vacancy:
    return Vacancy(
        j["company"],
        j["title"],
        j.get("location") or "",
        j["url"],
        j["source"],
        j["board_id"],
        str(j["job_id"]),
        j.get("requisition_id") or "",
        j.get("employment_type") or "",
        published=j.get("published_at") or "",
    )


def audit(root: Path = ROOT) -> tuple[Counter[str], dict[int, tuple[Vacancy, Result]]]:
    history = Submissions.load(root / "web/applications.sqlite3")
    with closing(readonly(root / "web/leads.sqlite3")) as db:
        active = [
            (g, v) for g, v in selection(db, history) if g in {"Priority", "Review"}
        ]
        rows = {
            i: (json.loads(raw), linked)
            for i, raw, linked in db.execute(
                "SELECT job_id,fields,application_ref FROM leads"
            )
        }
    queries = {
        int(v["Job Scout ID"]): web_job(v)
        for g, v in active
        if v.get("Evaluation") == "preliminary"
    }
    archived = set()
    applied = set()
    for lead_id, (v, linked) in rows.items():
        keys = urls(v.get("Application URL", "")) | set(
            json.loads(v.get("Source keys") or "[]")
        )
        keys.add(f"legacy/{lead_id}" if lead_id > 0 else f"web/{lead_id}")
        if is_archived(v):
            archived.update(keys)
        if linked or v.get("Lead status") == "Applied":
            applied.update(keys)
    pool: dict[str, list[Posting]] = defaultdict(list)
    indexed_urls: set[str] = set()
    legacy_ids: set[int] = set()
    seen: set[tuple[str, str, str]] = set()
    with closing(readonly(root / "job-scout.sqlite3")) as db:
        boards = {
            (s, b): (str(i), url or "")
            for s, b, i, url in db.execute(
                "SELECT source,board,employer,careers_url FROM sources WHERE mechanism='public_board'"
            )
        }
        owners: dict[str, set[str]] = defaultdict(set)
        for label, i in db.execute(
            "SELECT name,employer FROM aliases UNION SELECT official_name,id FROM employers"
        ):
            owners[employer(label)].add(str(i))

        def key(company: str) -> str:
            ids = owners.get(employer(company), set())
            return next(iter(ids)) if len(ids) == 1 else ""

        queries = {
            i: replace(q, employer_id=key(q.company)) for i, q in queries.items()
        }
        wanted = {
            q.employer_id or employer(q.company) for q in queries.values() if q.company
        }

        def add(
            ref: str,
            j: Vacancy,
            description: bool,
            stamp: str = "",
            stale: bool = False,
            *,
            feed: bool = False,
        ) -> None:
            owner = key(j.company)
            group = owner or employer(j.company)
            if group not in wanted:
                return
            identity = (j.provider, j.board, j.external)
            if all(identity):
                if identity in seen:
                    return
                seen.add(identity)
            registered, career = boards.get(identity[:2], ("", ""))
            verified = bool(feed and owner and owner == registered)
            url = urlsplit(j.url)
            official = (
                verified
                and bool(url.hostname)
                and (
                    (
                        url.hostname in HOSTS.get(j.provider, set())
                        and url.path.strip("/").split("/")[0] == j.board
                    )
                    or (url.hostname or "").removeprefix("www.")
                    == (urlsplit(career).hostname or "").removeprefix("www.")
                    and bool(j.external)
                    and j.external in j.url
                )
            )
            links = urls(j.url)
            if j.provider == "directory" and links & indexed_urls:
                return
            indexed_urls.update(links)
            links.add(ref)
            if all(identity):
                links.add(json.dumps(identity))
            pool[group].append(
                Posting(
                    ref,
                    replace(j, employer_id=owner),
                    verified,
                    official,
                    description,
                    stamp,
                    stale,
                    bool(links & archived),
                    bool(links & applied) or history.matches(j.company, j.title, links),
                )
            )

        for i, raw, stamp, misses in db.execute(
            "SELECT id,posting,last_seen,misses FROM jobs ORDER BY id"
        ):
            legacy_ids.add(i)
            data = json.loads(raw)
            if (key(data["company"]) or employer(data["company"])) in wanted:
                add(
                    f"legacy/{i}",
                    feed_job(data),
                    bool((data.get("description") or "").strip()),
                    stamp,
                    bool(misses),
                    feed=True,
                )
    for i, (v, _) in rows.items():
        if i in queries or i in legacy_ids and not v.get("Original description"):
            continue
        body = v.get("Original description", "")
        valid = bool(
            body
            and hashlib.sha256(body.encode()).hexdigest()
            == v.get("Description SHA-256")
        )
        add(f"web/{i}", web_job(v), valid, v.get("Retrieved UTC", ""), feed=valid)
    for file in (
        "h1/sources.sqlite3",
        "lifecycle/pilot.sqlite3",
        "market/referrals.sqlite3",
    ):
        if (root / file).exists():
            with closing(readonly(root / file)) as local:
                for i, raw, at in local.execute(
                    "SELECT job,record,seen FROM observations ORDER BY seen DESC,job"
                ):
                    data = json.loads(raw)["job"]
                    add(
                        f"{file.split('/')[0]}/{i}",
                        feed_job(data),
                        bool((data.get("description") or "").strip()),
                        str(at),
                        feed=True,
                    )
    directory = root / "wide/New-Grad-Positions.json"
    if directory.exists():
        for x in json.loads(directory.read_text()):
            company = re.sub(r" \([A-Z]{2,8}\)$", "", x["company_name"])
            if (key(company) or employer(company)) not in wanted:
                continue
            degree = " ".join(x.get("degrees") or []).lower().replace("'s", "")
            j = Vacancy(
                company,
                x["title"],
                "; ".join(x["locations"]),
                x["url"],
                "directory",
                urlsplit(x["url"]).hostname or "",
                str(x["id"]),
                degree=degree,
            )
            ref = re.search(r"/jobs/([0-9]+)", urlsplit(j.url).path)
            add("directory/" + (ref[1] if ref else j.external), j, False)
    return Counter(g for g, v in active), {
        i: (q, match(q, pool[q.employer_id or employer(q.company)]))
        for i, q in queries.items()
    }


def safe(value: str) -> str:
    return (
        re.sub(
            r"(?i)\S*(?:https?://|@|[?&=]|bearer\s+)\S+", "[redacted]", str(value or "")
        ).replace("\n", " ")
        or "—"
    )


def main() -> None:
    cli = argparse.ArgumentParser(description=__doc__)
    mode = cli.add_mutually_exclusive_group()
    mode.add_argument("--summary", action="store_true")
    mode.add_argument("--detailed", action="store_true")
    args = cli.parse_args()
    counts, results = audit()
    print(
        f"Priority {counts['Priority']} | Review {counts['Review']} | Preliminary {len(results)}"
    )
    totals = Counter(r.classification for _, r in results.values())
    print(" | ".join(f"{c.value}: {totals[c]}" for c in Confidence))
    for i, (q, r) in sorted(results.items()):
        flags = (" ARCHIVE" if r.archived else "") + (
            " APPLICATION" if r.applied else ""
        )
        print(
            f"{i} | {safe(q.company)} | {safe(q.title)} | {safe(q.location)} | {r.classification} ({len(r.candidates)}){flags}"
        )
        if args.detailed:
            print(
                "  Decision:",
                r.reason,
                "| description unavailable; no verified identity"
                if not r.candidates
                else "",
            )
            for e in r.candidates:
                p = e.posting
                j = p.job
                print(
                    " ",
                    safe(p.ref),
                    safe(j.provider),
                    safe(j.board),
                    safe(j.external),
                    "req",
                    safe(j.requisition),
                    safe(j.location),
                    "degree",
                    safe(j.degree),
                )
                print(
                    "  Description:",
                    "present" if p.description else "absent",
                    "published",
                    safe(j.published),
                    "observed",
                    safe(p.observed),
                    "stale" if p.stale else "current availability unknown",
                    "archive",
                    p.archived,
                    "application",
                    p.applied,
                )
                for label, items in [
                    ("Support", e.support),
                    ("Contradictions", e.conflicts),
                    ("Missing", e.missing),
                ]:
                    print(" ", label, ", ".join(items) or "—")


if __name__ == "__main__":
    main()
