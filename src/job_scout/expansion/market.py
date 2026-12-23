"""Private recurring marketplace intake. Only employer feeds supply scoreable jobs."""

import argparse
import imaplib
import json
import os
import re
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from dataclasses import asdict
from pathlib import Path
from typing import Any

from job_scout import daily, storage
from job_scout.config import Company, load_companies
from job_scout.models import JobPosting
from job_scout.retrieval import retrieve

from .alerts import DOMAINS, Row, decode, mailbox, marketplace
from .coverage import targeted
from .identity import identify
from .intake import ROOT as DIRECTORY
from .intake import key, resolve, save
from .sources import SCHEMA, Listing

ROOT = Path("private/market")
Data = dict[str, Any]


def read(name: str, default: Any) -> Any:
    path = ROOT / name
    return json.loads(path.read_text()) if path.exists() else default


def ingest(state: Data, rows: list[Row], kind: str) -> int:
    count = 0
    for row in rows:
        pair = marketplace(row["url"])
        if not pair or not key(row["company"]) or not row["title"].strip():
            continue
        source, number = pair
        ref = source + ":" + number
        value = state.setdefault("jobs", {}).setdefault(ref, {**row, "channels": []})
        if (
            key(value["company"]) != key(row["company"])
            or value["title"].casefold() != row["title"].casefold()
        ):
            value["conflict"] = True
        if kind not in value["channels"]:
            value["channels"].append(kind)
        for k, v in row.items():
            if v and not value.get(k):
                value[k] = v
        count += 1
    return count


def collect(state: Data, source: str) -> Data:
    seen = state.setdefault("messages", {})
    counts: Counter[str] = Counter()
    try:
        for uid, raw, arrival in mailbox(source, set(seen)):
            try:
                if len(raw) > 3000000:
                    raise ValueError("oversize")
                platform, message, rows = decode(
                    raw, os.environ.get("SCOUT_AUTHSERV", "mx.google.com"), arrival
                )
                if platform != source:
                    raise ValueError("sender mismatch")
            except (ValueError, LookupError, TypeError, UnicodeError):
                counts["unparsed"] += 1
                continue
            if message not in seen:
                counts["alerts"] += 1
                counts["postings"] += ingest(state, rows, "email")
                seen[message] = arrival
            seen[uid] = arrival
    except (KeyError, ValueError, OSError, imaplib.IMAP4.error) as error:
        return {
            **counts,
            "status": type(error).__name__
            if not isinstance(error, KeyError)
            else "not configured",
        }
    return {**counts, "status": "partial" if counts["unparsed"] else "ok"}


def blocked(row: Row) -> bool:
    text = row["title"] + " " + row.get("employment", "")
    return bool(
        re.search(
            r"\b(interns?|internship|undergraduate|freelance|AI trainer|AI training task)\b",
            text,
            re.IGNORECASE,
        )
        or key(row["company"]) == "handshakeai"
    )


def applications(history: list[Data]) -> tuple[set[str], set[tuple[str, str]]]:
    links = set()
    titles = set()
    for app in history:
        titles.add((key(app["company"]), key(app["title"])))
        for url in app["links"]:
            links.add(storage.canonical(url))
            if pair := marketplace(url):
                links.add(":".join(pair))
    return links, titles


def candidates(
    rows: list[Data], companies: list[Company], directory: Data
) -> dict[tuple[str, str], Company]:
    names = {key(r["company"]) for r in rows}
    selected = {
        (c.provider, c.board_id): c
        for c in companies
        if names.intersection(key(n) for n in (c.name, *c.aliases))
    }
    for r in [*directory.values(), *rows]:
        name = r.get("name") or r.get("company")
        if not name or key(name) not in names:
            continue
        pair = resolve(r.get("application_url") or r.get("url", ""))
        if pair and len(pair[1]) <= 100:
            selected.setdefault(pair, Company(name, pair[1], pair[0], focused=True))
    return selected


def reconcile(
    db: sqlite3.Connection,
    state: Data,
    history: list[Data],
    companies: list[Company],
    feeds: Data,
    stamp: str,
) -> Data:
    paths, applied = applications(history)
    by_name: dict[str, set[str]] = defaultdict(set)
    for c in companies:
        for name in (c.name, *c.aliases):
            by_name[key(name)].add(c.provider + ":" + c.board_id)
    for entry in [
        *read("boards.json", []),
        *(
            {"company": a["company"], "url": link}
            for a in history
            for link in a["links"]
        ),
    ]:
        pair = resolve(entry["url"])
        if pair and any((c.provider, c.board_id) == pair for c in companies):
            by_name[key(entry["company"])].add(":".join(pair))
    known_ids = {
        (p, b, i) for p, b, i in db.execute("select source,board,external_id from jobs")
    }
    reserved = {
        storage.canonical(url)
        for (url,) in db.execute(
            "select json_extract(posting,'$.url') from jobs where application!='none' or feedback!='unseen' or id in (select job from historical_apps)"
        )
    }
    known = {
        r[0]: r[1:]
        for r in db.execute(
            "select canonical,id,misses,queue,application,feedback from jobs"
        )
    }
    paths.update(u for u, r in known.items() if r[3] != "none")
    live: dict[str, list[JobPosting]] = defaultdict(list)
    for token, feed in feeds.items():
        for job in feed["jobs"]:
            live[token].append(storage.restore(json.dumps(job, default=str)))
    settings = daily.load_settings(
        argparse.Namespace(
            profile=Path("private/profile.toml"),
            search=Path("private/search.toml"),
            priority=None,
        )
    )
    output: Data = {
        "checked": stamp,
        "sources": {t: f["status"] for t, f in feeds.items()},
        "jobs": {},
        "history": [],
        "adjacent": [],
    }
    for ref, row in [*state.get("jobs", {}).items(), *(("", app) for app in history)]:
        name = key(row["company"])
        direct = {
            storage.canonical(u) for u in row.get("links", []) if not marketplace(u)
        }
        if row.get("application_url"):
            direct.add(storage.canonical(row["application_url"]))
        tokens = by_name[name]
        explicit = {
            ":".join(pair) for u in row.get("links", []) if (pair := resolve(u))
        }
        boards = (
            tokens
            | explicit
            | {
                t
                for t, posts in live.items()
                if posts and key(posts[0].company) == name
            }
        )
        possible = [
            j
            for t in boards
            for j in live[t]
            if j.title.casefold().strip() == row["title"].casefold().strip()
        ]
        exact = [
            j for t in boards for j in live[t] if storage.canonical(j.url) in direct
        ]
        if ref and any(j not in possible for j in exact):
            exact = []
        ids = sorted({known[u][0] for u in direct if u in known})
        item: Data = {
            "monitored": bool(tokens),
            "direct_ids": ids,
            "same_title": [j.url for j in possible],
            "held": bool(row.get("conflict")),
            "excluded": blocked(row),
        }
        if not ref:
            output["history"].append(
                {
                    **item,
                    "source": row["source"],
                    "active_exact": len(exact) == 1,
                    "audit_ids": [
                        known[u][0]
                        for u in direct
                        if u in known and known[u][2] == "audit"
                    ],
                }
            )
            continue
        item["applied"] = ref in paths or bool(direct & paths)
        item["prior_decision"] = bool(direct & reserved)
        item["possible_application"] = (name, key(row["title"])) in applied
        output["jobs"][ref] = item
        if len(exact) == 1 and not item["held"]:
            item["canonical"] = exact[0].url
        elif possible:
            item["held"] = True
    # A referral can uncover other distinct jobs. Never transfer the marketplace ID.
    seen = set()
    relevant_boards = {
        t for r in state.get("jobs", {}).values() for t in by_name[key(r["company"])]
    }
    market_names = {key(r["company"]) for r in state.get("jobs", {}).values()}
    configured = {c.provider + ":" + c.board_id for c in companies}
    lookup: dict[str, list[str]] = defaultdict(list)
    for ref, rec in output["jobs"].items():
        for link in rec["same_title"]:
            lookup[storage.canonical(link)].append(ref)
    for token, jobs in live.items():
        if token not in relevant_boards and not any(
            key(j.company) in market_names for j in jobs
        ):
            continue
        for j in jobs:
            url = storage.canonical(j.url)
            if (
                url in known
                or (j.source, j.board_id, j.job_id) in known_ids
                or (token in configured and url not in lookup)
                or (url not in lookup and not targeted(j.title, j.description or ""))
                or url in seen
                or not j.description
                or feeds[token]["status"] != "complete"
            ):
                continue
            seen.add(url)
            if (
                url in paths
                or url in reserved
                or any(
                    output["jobs"][r]["applied"]
                    or output["jobs"][r]["possible_application"]
                    or output["jobs"][r]["excluded"]
                    for r in lookup.get(url, [])
                )
                or (key(j.company), key(j.title)) in applied
                or blocked(asdict(j) | {"employment": j.employment_type or ""})
            ):
                continue
            decision = settings.assess(j)
            output["adjacent"].append(
                {
                    "company": j.company,
                    "title": j.title,
                    "location": j.location,
                    "url": j.url,
                    "board": token,
                    "published": j.published_at.isoformat() if j.published_at else None,
                    "monitored": token in configured,
                    "referral_candidates": lookup.get(url, []),
                    "queue": decision.queue,
                    "fit": decision.fit.score,
                    "reason": decision.reason,
                    "geo": str(decision.priority.geo.state),
                }
            )
    return output


def main(argv: list[str] | None = None) -> int:
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--tracker",
        action="store_true",
        help="Read live Applications through existing Sheets authorization",
    )
    parser.add_argument("--index", type=Path)
    parser.add_argument("--no-mail", action="store_true")
    parser.add_argument(
        "--snapshot", action="store_true", help="Replay private feed checks offline"
    )
    args = parser.parse_args(argv)
    ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    state = read("state.json", {})
    stamp = storage.now()
    health: Data = {}
    if args.index:
        health["index_rows"] = ingest(
            state, json.loads(args.index.read_text()), "public index"
        )
    if not args.no_mail:
        for source in DOMAINS:
            health[source] = collect(state, source)
    save(ROOT / "state.json", state)
    if not state.get("jobs"):
        with (ROOT / "runs.jsonl").open("a") as stream:
            stream.write(
                json.dumps({"at": stamp, "health": health, "feeds": {}}) + "\n"
            )
        print(health)
        return 1 if not args.no_mail else 0
    if args.tracker:
        import httpx

        from job_scout.sheets import google
        from job_scout.sheets.workbook import Book

        tracker = google.config()
        with httpx.Client(timeout=60) as client:
            book = Book(google.Google(tracker, client).request(), tracker)
        save(
            ROOT / "history.json",
            [
                {
                    "company": v[1],
                    "title": v[2],
                    "source": v[6],
                    "links": re.findall(r"https?://[^\s<>]+", str(v[7])),
                }
                for v in book.records.values()
            ],
        )
    history = read("history.json", [])
    companies = load_companies(Path("private/config.toml"))
    rows = list(state.get("jobs", {}).values())
    directory = DIRECTORY / "directory.json"
    crosswalk = [
        {"company": a["company"], "url": url} for a in history for url in a["links"]
    ]
    selected = candidates(
        [*rows, *crosswalk],
        companies,
        (json.loads(directory.read_text()) if directory.exists() else {})
        | read("directory.json", {}),
    )
    feeds: Data = {}
    if args.snapshot:
        for path in (ROOT / "feeds").glob("*.json"):
            feeds[path.stem.replace("-", ":", 1)] = json.loads(path.read_text())
    elif selected:
        (ROOT / "feeds").mkdir(exist_ok=True)
        for c, f in retrieve(list(selected.values())):
            save(ROOT / "feeds" / f"{c.provider}-{c.board_id}.json", asdict(f))
            feeds[c.provider + ":" + c.board_id] = asdict(f)
    with closing(sqlite3.connect(f"file:{storage.DATABASE}?mode=ro", uri=True)) as db:
        result = reconcile(db, state, history, companies, feeds, stamp)
    with closing(sqlite3.connect(ROOT / "referrals.sqlite3")) as ledger, ledger:
        ledger.executescript(SCHEMA)
        for ref, r in state.get("jobs", {}).items():
            source, number = ref.split(":")
            post = JobPosting(
                source,
                "alerts",
                number,
                r["company"],
                r["title"],
                r["url"],
                r.get("location"),
            )
            rec = result["jobs"][ref]
            ident, _ = identify(
                ledger,
                Listing(post, "unverified", original=rec.get("canonical", "")),
                stamp[:10],
                stamp,
                rec["direct_ids"][0]
                if rec.get("canonical") and len(rec["direct_ids"]) == 1
                else None,
            )
            rec["referral_id"] = ident
    result.update(
        health=health,
        replay=args.snapshot,
        history_rows=len(history),
        live_tracker=args.tracker,
    )
    save(
        ROOT / "review.json",
        sorted(
            [r for r in result["adjacent"] if r["queue"] != "audit"],
            key=lambda r: -(r["fit"] or 0),
        ),
    )
    save(ROOT / "report.json", result)
    save(
        ROOT / "unresolved.json",
        sorted(
            {
                state["jobs"][k]["company"]
                for k, v in result["jobs"].items()
                if not v["monitored"]
                and not v["excluded"]
                and not v["applied"]
                and not v["same_title"]
            }
        ),
    )
    if not args.snapshot:
        save(ROOT / "live-report.json", result)
    with (ROOT / "runs.jsonl").open("a") as stream:
        stream.write(
            json.dumps(
                {
                    "at": stamp,
                    "health": health,
                    "feeds": result["sources"],
                    "replay": args.snapshot,
                }
            )
            + "\n"
        )
    print(
        health,
        Counter(k.split(":")[0] for k in result["jobs"]),
        Counter(result["sources"].values()),
        Counter(r["queue"] for r in result["adjacent"]),
    )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
