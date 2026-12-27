"""Approval-gated daily shortlist. Only R:Z are owned by the queue."""

import sqlite3
from collections import Counter
from pathlib import Path
from typing import Any

from job_scout import daily, lifecycle, registry, storage
from job_scout.sheets.availability import Check
from job_scout.sheets.plan import Plan, build, digest, identity, urls
from job_scout.sheets.sync import commit, local_hash, verify
from job_scout.sheets.workbook import LEADS, Book, write

VERSION = "queue-1"
HEAD = [
    "Daily rank",
    "Application queue",
    "Suggested CV",
    "Qualification check",
    "Link verification",
    "Checked UTC",
    "Archive reason",
    "Archived UTC",
    "Previous queue",
]
ROOT = Path("private/rolling")
Data = dict[str, Any]


def lead_ids(book: Book) -> dict[int, int]:
    t = book.tabs[LEADS]
    ids = {}
    for i in range(2, t.size + 1):
        v = t.val(i, 0)
        if v == "":
            if any(t.row(i, 26)):
                raise ValueError("Orphan row")
            continue
        if not str(v).isdigit() or int(v) in ids:
            raise ValueError("Ambiguous ID")
        ids[int(v)] = i
    return ids


def tier(rank: int) -> str:
    return (
        "Apply today"
        if rank <= 10
        else "High priority"
        if rank <= 30
        else "Worth reviewing"
    )


def layout(sheet: int, size: int, last: int, first: bool) -> list[Data]:
    grid = {
        "sheetId": sheet,
        "startRowIndex": 0,
        "endRowIndex": size,
        "startColumnIndex": 0,
        "endColumnIndex": 26,
    }
    req = []
    if first:
        req.extend(
            [
                {
                    "appendDimension": {
                        "sheetId": sheet,
                        "dimension": "COLUMNS",
                        "length": 9,
                    }
                },
                write(sheet, 1, 17, HEAD),
                {
                    "copyPaste": {
                        "source": dict(
                            grid, startColumnIndex=16, endColumnIndex=17, endRowIndex=1
                        ),
                        "destination": dict(grid, startColumnIndex=17, endRowIndex=1),
                        "pasteType": "PASTE_FORMAT",
                    }
                },
            ]
        )
        for i, width in enumerate((90, 155, 155, 380, 160, 185, 275, 185, 145), 17):
            req.append(
                {
                    "updateDimensionProperties": {
                        "range": {
                            "sheetId": sheet,
                            "dimension": "COLUMNS",
                            "startIndex": i,
                            "endIndex": i + 1,
                        },
                        "properties": {"pixelSize": width},
                        "fields": "pixelSize",
                    }
                }
            )
        req.append(
            {
                "repeatCell": {
                    "range": dict(
                        grid, startRowIndex=1, startColumnIndex=20, endColumnIndex=21
                    ),
                    "cell": {"userEnteredFormat": {"wrapStrategy": "WRAP"}},
                    "fields": "userEnteredFormat.wrapStrategy",
                }
            }
        )
    return req


def order(sheet: int, size: int, last: int) -> list[Data]:
    grid = {
        "sheetId": sheet,
        "startRowIndex": 0,
        "endRowIndex": size,
        "startColumnIndex": 0,
        "endColumnIndex": 26,
    }
    return [
        {
            "sortRange": {
                "range": dict(grid, startRowIndex=1, endRowIndex=last),
                "sortSpecs": [{"dimensionIndex": 17, "sortOrder": "ASCENDING"}],
            }
        },
        {
            "setBasicFilter": {
                "filter": {
                    "range": grid,
                    "criteria": {
                        "18": {"hiddenValues": ["Archived"]},
                        "14": {"hiddenValues": ["Applied", "Dismissed"]},
                    },
                }
            }
        },
    ]


def prepare(
    db: sqlite3.Connection,
    book: Book,
    state: Data,
    checks: dict[int, Check],
    pool: dict[int, list[str]],
    stamp: str,
    limit: int = 50,
    holds: frozenset[int] = frozenset(),
) -> Plan:
    if not 1 <= limit <= 60:
        raise ValueError("Invalid queue depth")
    t = book.tabs[LEADS]
    prev = state.get("rolling", {})
    first = not prev
    if t.row(1, 26)[17:] != ([""] * 9 if first else HEAD):
        raise ValueError("Unexpected queue columns")
    ids = lead_ids(book)
    groups, _ = registry.link(db, persist=False)
    prior = {groups[k]: k for k in sorted(ids, reverse=True)}
    records = {
        r["id"]: r
        for r in db.execute(
            "SELECT * FROM jobs WHERE misses=0 OR id IN (SELECT job FROM events)"
        )
    }
    blocked = lifecycle.historical(db, groups)
    blocked.update(
        groups[k]
        for (k,) in db.execute(
            "SELECT id FROM jobs WHERE feedback NOT IN ('unseen','interested','revisit') OR application!='none'"
        )
        if k in groups
    )
    applied = {identity(str(v[1]), str(v[2])) for v in book.records.values()}
    links = {u for v in book.records.values() for u in urls(str(v[7]))}
    held = set()
    for k, i in ids.items():
        if t.val(i, 14) in ("Applied", "Dismissed"):
            held.add(groups[k])
        if prev and prev.get(str(k)) != t.row(i, 26)[17:]:
            raise ValueError(f"Queue conflict #{k}")
    ranks: dict[int, int] = {}
    reasons = {}
    used = set()
    employers = Counter[int]()
    owners = {
        (r[0], r[1]): r[2]
        for r in db.execute("select source,board,employer from sources")
    }
    pool = pool.copy()
    # Keep screened replacements across days, even after they leave the new-job pool.
    for sid, previous in sorted(prev.items(), key=lambda item: item[1][0]):
        if (
            int(sid) in ids
            and previous[2]
            and (previous[1] != "Archived" or t.val(ids[int(sid)], 14) == "Revisit")
        ):
            pool.setdefault(int(sid), previous[2:4])
    for k in dict.fromkeys([*pool, *ids]):
        r = records[k]
        j = storage.restore(r["posting"])
        g = groups[k]
        i = ids.get(k, 0)
        status = t.val(i, 14) if i else ""
        check = checks[k]
        employer = owners[j.source, j.board_id]
        token = (employer, identity("", j.title))
        reason = ""
        if status == "Applied" or r["application"] != "none":
            reason = "Application history"
        elif status == "Dismissed" or r["feedback"] in (
            "dismissed",
            "not_interested",
            "not_qualified",
        ):
            reason = "Dismissed by reviewer"
        elif g in blocked or g in held:
            reason = "Prior decision or linked application"
        elif g in prior and prior[g] != k or token in used:
            reason = "Duplicate or alternate location"
        elif (
            identity(j.company, j.title) in applied
            or r["canonical"] in links
            or k in holds
        ):
            reason = "Possible application match"
        elif not check.active:
            reason = check.state
        elif r["misses"] or r["queue"] == "audit":
            reason = "Inactive or suitability restriction"
        elif k not in pool:
            reason = "Outside reviewed shortlist"
        elif i and prev and prev[str(k)][1] == "Archived" and status != "Revisit":
            reason = prev[str(k)][6]
        elif employers[employer] >= 2 or len(ranks) >= limit:
            reason = "Reserve"
        if reason:
            reasons[k] = reason
        else:
            used.add(token)
            employers[employer] += 1
            ranks[k] = len(ranks) + 1
    plan = build(db, book, state, stamp, shortlist=set(ranks))
    if plan.conflicts:
        raise ValueError(str(plan.conflicts))
    if plan.added:
        raise ValueError("Unexpected application")
    # The normal planner also screens matches across linked requisitions.
    ranks = {
        k: n
        for n, k in enumerate((k for k in ranks if str(k) in plan.state["leads"]), 1)
    }
    for req in plan.requests:
        if "appendDimension" in req:
            raise ValueError("Review capacity before adding leads")
        u = req["updateCells"]
        s = u["start"]
        if s["sheetId"] != t.id or s["columnIndex"] in (14, 16):
            raise ValueError("Manual field conflict")
        if len(u["rows"][0]["values"]) == 16:
            k = int(u["rows"][0]["values"][0]["userEnteredValue"]["numberValue"])
            ids[k] = s["rowIndex"] + 1
    extra = {}
    touched = False
    for k, i in ids.items():
        check = checks[k]
        old = prev.get(str(k), [])
        rank = ranks.get(k, 0)
        reason = reasons.get(k, "")
        cv, note = pool.get(k, ["", ""])[:2]
        prior_queue = old[1] if old else t.val(i, 8) or "New"
        continuing = bool(old and old[1] == "Archived" and not rank)
        fields = [
            rank or 9999,
            tier(rank) if rank else "Archived",
            cv,
            note,
            check.state,
            old[5] if old and old[4] == check.state else check.checked,
            reason,
            "" if rank else old[7] if continuing else stamp,
            old[8]
            if old and (continuing or rank and old[1] == tier(rank))
            else prior_queue,
        ]
        if fields != old:
            touched = True
            plan.requests.append(write(t.id, i, 17, fields))
        extra[str(k)] = fields
        if check.active:
            base = t.row(i, 14)
            if not base[0]:
                base = next(
                    [
                        next(iter(v["userEnteredValue"].values()))
                        for v in a["updateCells"]["rows"][0]["values"][:14]
                    ]
                    for a in plan.requests
                    if a["updateCells"]["start"]["rowIndex"] == i - 1
                    and a["updateCells"]["start"]["columnIndex"] == 0
                )
            for a in plan.requests:
                u = a["updateCells"]
                pos = u["start"]
                if (
                    pos["rowIndex"] == i - 1
                    and len(u["rows"][0]["values"]) == 1
                    and pos["columnIndex"] < 14
                ):
                    base[pos["columnIndex"]] = next(
                        iter(u["rows"][0]["values"][0]["userEnteredValue"].values())
                    )
            if base[13] != check.url:
                base[13] = check.url
                plan.requests.append(write(t.id, i, 13, [check.url]))
                plan.state["leads"][str(k)]["hash"] = digest(base)
    plan.state["rolling"] = extra
    if touched:
        plan.requests = (
            layout(t.id, t.size, max(ids.values()), first)
            + plan.requests
            + order(t.id, t.size, max(ids.values()))
        )
    return plan


def confirm(db: sqlite3.Connection, book: Book, key: str, journal: Data) -> None:
    if not verify(book, journal) or digest(book.records) != journal["apps"]:
        raise ValueError("Readback mismatch")
    ids = lead_ids(book)
    for sid, expected in journal["state"]["rolling"].items():
        if book.tabs[LEADS].row(ids[int(sid)], 26)[17:] != expected:
            raise ValueError(f"Readback conflict #{sid}")
    if local_hash(db, journal["updates"]) != journal["local_before"]:
        raise ValueError("Local decisions changed")
    commit(db, key, journal["state"], journal["updates"])


def reserve(
    db: sqlite3.Connection, existing: set[int], pool: dict[int, list[str]]
) -> None:
    """Add a small screened reserve. Publication breaks ties within fit bands."""
    import re

    from job_scout.calibration.refresh import qualification_review
    from job_scout.expansion.coverage import targeted

    n = 0
    for row in db.execute("""SELECT j.*,p.original FROM jobs j JOIN publication p ON j.id=p.job
    WHERE misses=0 AND queue='priority' AND feedback='unseen' AND application='none'
    AND json_extract(assessment,'$.priority.geo.state')='yes'
    ORDER BY cast(json_extract(assessment,'$.fit.score')/10 as int) DESC,
    CASE WHEN confidence='high' THEN original END DESC,id"""):
        k = row["id"]
        if k in existing or k in pool:
            continue
        j = storage.restore(row["posting"])
        body = j.description or ""
        if not targeted(j.title, body) or qualification_review(body):
            continue
        if re.search(
            r"senior|lead|manager|staff|principal|director|deployment|agent|robot|runtime|security|kernel|systems engineer|reinforcement|procurement|platform",
            j.title,
            re.IGNORECASE,
        ):
            continue
        if re.search(
            r"clearance|citizenship required|must be a (?:u\.?s\.?|citizen)|u\.?s\.? person|ITAR|no sponsorship|cannot sponsor|current student|enrolled|class of|graduat\w+ (?:date|between|in 20)|[3-9]\+? years|industry experience required|proprietary trading experience|financial markets experience|commercial experience|live trading|contractor|professional experience required",
            body,
            re.IGNORECASE,
        ):
            continue
        if not re.search(
            r"recent graduates|academic research|physics|doctoral research|research or industry|research experience|industry or research",
            body,
            re.IGNORECASE,
        ):
            continue
        if not re.search(r"python|tensorflow|pytorch|c\+\+", body, re.IGNORECASE):
            continue
        cv = (
            "Quantitative Research"
            if "quant" in j.title.lower()
            else "Machine Learning"
            if "learning" in j.title.lower()
            else "Research Scientist"
        )
        pool[k] = [
            cv,
            "New screening candidate. Verify specialty, experience and work authorization before applying.",
        ]
        n += 1
        if n >= 20:
            break


def output(
    plan: Plan,
    book: Book,
    db: sqlite3.Connection,
    stamp: str,
    key: str,
    checks: dict[int, Check],
) -> Data:
    from job_scout.sheets.google import save

    journal = {
        "key": key,
        "state": plan.state,
        "total": book.total,
        "apps": digest(book.records),
        "updates": plan.local,
        "local_before": local_hash(db, plan.local),
        "stamp": stamp,
        "version": VERSION,
    }
    save("queue-journal.json", journal)
    active = sorted(
        (v[0], int(k), v)
        for k, v in plan.state["rolling"].items()
        if v[1] != "Archived"
    )
    lines = [
        "# Application queue",
        stamp,
        "Authorization unverified unless independently confirmed.",
    ]
    for rank, k, v in active:
        j = storage.restore(
            db.execute("select posting from jobs where id=?", (k,)).fetchone()[0]
        )
        lines.append(
            f"{rank}. {v[1]} · [#{k} {j.company} — {j.title}]({checks[k].url}) · {j.location} · {v[2]} · {v[3]}"
        )
    (ROOT / "digest.md").write_text("\n\n".join(lines))
    return journal


def main() -> None:
    import argparse
    import json
    import os
    from dataclasses import asdict
    from datetime import datetime

    import httpx

    from job_scout.config import load_companies
    from job_scout.sheets import google
    from job_scout.sheets.availability import inspect
    from job_scout.sheets.sync import state_for

    os.umask(0o077)
    ROOT.mkdir(parents=True, exist_ok=True)
    parser = argparse.ArgumentParser()
    parser.add_argument("--approve")
    parser.add_argument("--current", action="store_true")
    args = parser.parse_args()
    key = google.config()
    if (google.ROOT / "pending.json").exists():
        raise ValueError("Resolve the pending tracker write first")
    with storage.database() as db, httpx.Client(timeout=60) as client:
        api = google.Google(key, client)
        raw = api.request()
        book = Book(raw, key)
        pending = google.ROOT / "rolling-pending.json"
        if pending.exists():
            confirm(db, book, key, google.read(pending.name))
            pending.unlink()
            print("Recovered previous write without resending")
            return
        if not args.approve and not args.current:
            import argparse as parsing

            settings = daily.load_settings(
                parsing.Namespace(
                    profile=Path("private/profile.toml"),
                    search=Path("private/search.toml"),
                    priority=None,
                )
            )
            boards = daily.due(
                db,
                load_companies(Path("private/config.toml")),
                datetime.fromisoformat(storage.now()),
            )
            if boards:
                daily.daily(db, boards, settings, False)
        ids = lead_ids(book)
        if args.approve:
            saved = google.read("rolling-preview.json")
            stamp = saved["stamp"]
            if (
                not 0
                <= (
                    datetime.fromisoformat(storage.now())
                    - datetime.fromisoformat(stamp)
                ).total_seconds()
                < 900
            ):
                raise ValueError("Repeat preview")
            checks = {int(k): Check(**v) for k, v in saved["checks"].items()}
            pool = {int(k): v for k, v in saved["pool"].items()}
        else:
            pool = {}
            if (ROOT / "pool.txt").exists():
                for line in (ROOT / "pool.txt").read_text().splitlines():
                    number, cv, note = line.split("|")
                    pool[int(number)] = [cv, note]
            for sid, fields in sorted(
                state_for(db, key).get("rolling", {}).items(),
                key=lambda item: item[1][0],
            ):
                if fields[1] != "Archived":
                    pool.setdefault(int(sid), fields[2:4])
            reserve(db, set(ids), pool)
            rows = {}
            for k in ids.keys() | pool.keys():
                row = db.execute(
                    "select posting,misses from jobs where id=?", (k,)
                ).fetchone()
                j = storage.restore(row[0])
                rows[k] = (
                    j,
                    book.tabs[LEADS].val(ids[k], 13) if k in ids else j.url,
                    row[1],
                )
            checks = inspect(rows, load_companies(Path("private/config.toml")))
            raw = api.request()
            book = Book(raw, key)
            if ids != lead_ids(book):
                raise ValueError("Lead set changed during checks")
            stamp = storage.now()
        holds = (
            frozenset(int(i) for i in json.loads((ROOT / "holds.json").read_text()))
            if (ROOT / "holds.json").exists()
            else frozenset()
        )
        plan = prepare(db, book, state_for(db, key), checks, pool, stamp, holds=holds)
        code = digest([key, stamp, plan.signature(), book.records])[:16]
        if not args.approve:
            google.save(
                "rolling-preview.json",
                {
                    "stamp": stamp,
                    "checks": {str(k): asdict(v) for k, v in checks.items()},
                    "pool": pool,
                    "requests": plan.requests,
                    "warnings": plan.warnings,
                },
            )
            output(plan, book, db, stamp, key, checks)
            print(
                f"Preview {len(plan.requests)} requests. Check private/rolling/digest.md and private/sheets/rolling-preview.json. Approve within 15 minutes with --approve {code}"
            )
            return
        if args.approve != code:
            raise ValueError("Plan changed or approval mismatch")
        journal = output(plan, book, db, stamp, key, checks)
        if plan.requests:
            google.save("backup-queue-" + stamp.replace(":", "-") + ".json", raw)
            google.save(pending.name, journal)
            api.request(plan.requests)
            book = Book(api.request(), key)
        confirm(db, book, key, journal)
        pending.unlink(missing_ok=True)
        google.save("queue-log-" + stamp.replace(":", "-") + ".json", journal)
        print("Tracker verified")


if __name__ == "__main__":
    main()
