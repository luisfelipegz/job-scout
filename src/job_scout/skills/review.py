"""Review order describes information needs, never learning value."""

import argparse
import json
import sqlite3
from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from job_scout.discovery import AREAS
from job_scout.profile import LEVEL, load_profile

from . import inventory as inv
from .extract import INDEX, key
from .market import load

Row = dict[str, Any]
COMMANDS = (
    "refresh",
    "profile",
    "review",
    "gaps",
    "edit",
    "add",
    "history",
    "reconcile",
)
SCALE = "unknown = unanswered · none = no current ability · basic = guided tasks · working = independent routine use · advanced = complex work · expert = specialist design and mentoring"
STATES = ("strong", "partial", "absent", "unavailable")


def comparison(level: str, confirmed: bool, cv: str, n: Row) -> str:
    if not n.get("total"):
        return "no observed demand"
    if level == "none" and confirmed:
        return "confirmed gap"
    if level not in LEVEL:
        return "unknown"
    if confirmed and cv in ("absent", "partial"):
        return "presentation"
    if cv != "strong":
        return "unknown"
    levels = n["levels"]
    if not levels:
        return "unknown"
    if any(LEVEL[v] > LEVEL[level] for v in levels):
        return "potentially below"
    return "sufficient for stated levels"


def priority(r: Row) -> tuple[int, str]:
    n = r["counts"]
    score = (
        4 * n.get("actionable", 0)
        + 2 * n.get("recommended", 0)
        + 2 * n.get("required", 0)
        + n.get("preferred", 0)
        + r["breadth"]
    )
    score *= 1 + int(r["level"] == "unknown") + int(r["cv"] == "partial")
    return -score, r["id"]


def entries(db: sqlite3.Connection, area: str = "all") -> list[Row]:
    cvs = json.loads(db.execute("SELECT cvs FROM skill_meta").fetchone()[0])
    rows = []
    for raw in db.execute("SELECT * FROM skill_inventory ORDER BY id"):
        r = dict(raw)
        evidence = json.loads(r["evidence"])
        documents = {
            name: evidence.get(name, {}).get("status", "absent") for name in cvs
        }
        cv = min(documents.values(), key=STATES.index, default="unavailable")
        level = r["current_level"] or r["inferred"]
        demand = json.loads(r["demand"])
        counts = demand.get(area, {})
        if area != "all" and not counts:
            continue
        r.update(
            cv=cv,
            documents=documents,
            level=level,
            counts=counts,
            breadth=max(0, len(demand) - 1),
            gap=comparison(level, r["confirmed"], cv, counts),
            evidence=evidence,
            demand=demand,
            presentation=[
                k
                for k, v in documents.items()
                if v != "strong" and r["confirmed"] and level in LEVEL and counts
            ],
        )
        rows.append(r)
    return rows


def detail(r: Row) -> str:
    n = r["counts"]
    lines = [
        f"{r['name']} [{r['id']}] · {r['family']} · {r['gap']}",
        f"Current {r['level']} ({'confirmed' if r['confirmed'] else 'draft' if r['current_level'] else 'estimate'}) · target {r['target'] or 'unset'} · reviewed {r['reviewed'] or 'never'}",
        f"Inferred {r['inferred']} ({r['confidence']}) · CV {r['cv']} · notes {r['notes']}",
        f"Demand {n.get('total', 0)} · required {n.get('required', 0)} · preferred {n.get('preferred', 0)} · recommended {n.get('recommended', 0)} · actionable {n.get('actionable', 0)} · uncertain {n.get('uncertain', 0)} · explicit mandatory levels {n.get('levels', {})}",
    ]
    for name, e in r["evidence"].items():
        lines.append(f"{name} ({e['status']}) — {e['excerpt']}")
    for name, status in r["documents"].items():
        if status == "absent":
            lines.append(f"{name} — no clear matching evidence")
    for name in r["presentation"]:
        lines.append(
            f"Check existing evidence for {name} before describing this skill."
        )
    return "\n".join(lines)


def listing(rows: list[Row]) -> str:
    lines = [
        "|Skill|Family|Current|Target|Source|CV|Demand|Required|Preferred|Recommended|Actionable|Comparison|",
        "|---|" + "---|" * 11,
    ]
    for r in rows:
        n = r["counts"]
        vals = [
            r["name"],
            r["family"],
            r["level"],
            r["target"] or "—",
            "confirmed"
            if r["confirmed"]
            else "draft"
            if r["current_level"]
            else "estimate",
            r["cv"],
            *[
                n.get(k, 0)
                for k in ("total", "required", "preferred", "recommended", "actionable")
            ],
            r["gap"],
        ]
        lines.append("|" + "|".join(str(v).replace("|", "/") for v in vals) + "|")
    return "\n".join(lines)


def report(db: sqlite3.Connection) -> str:
    meta = db.execute("SELECT * FROM skill_meta").fetchone()
    rows = entries(db)
    queue = sorted((r for r in rows if not r["confirmed"]), key=priority)
    cv = Counter(r["cv"] for r in rows)
    inferred = sum(r["inferred"] != "unknown" and not r["current_level"] for r in rows)
    lines = [
        "# Private skill inventory",
        f"{meta['snapshot']} · {meta['taxonomy']} · CV files {meta['cvs']}",
        f"{len(rows)} skills including {sum(r['custom'] for r in rows)} candidate-only. Confirmed {len(rows) - len(queue)}, draft {sum(bool(r['current_level']) and not r['confirmed'] for r in rows)}, unconfirmed estimates {inferred}, unknown proficiency {sum(r['level'] == 'unknown' for r in rows)}.",
        f"Best CV evidence — strong {cv['strong']}, partial {cv['partial']}, absent {cv['absent']}, unavailable {cv['unavailable']}.",
        f"Confirmed gaps {sum(r['gap'] == 'confirmed gap' for r in rows)}. Confirmed skills with presentation gaps {sum(bool(r['presentation']) for r in rows)}.",
        "Profile and CV estimates have no confirmation until you review them. A sufficient comparison covers only explicitly stated mandatory levels. It cannot establish job eligibility.",
        "Only supplied text variants count. Profile levels are unconfirmed imports. Missing keywords prove no deficit. Unknown comparisons include jobs without explicit levels. Counts overlap across areas.",
        "## Review first",
        "This orders questions, not learning investments.",
        listing(queue[:20]),
        "## Demand comparisons",
        "|Area|Skills|Sufficient for explicit levels|Potentially below|Presentation|Confirmed gap|Unknown|",
        "|---|---|---|---|---|---|---|",
    ]
    for area in ("all", *AREAS):
        c = Counter(r["gap"] for r in entries(db, area) if r["counts"])
        lines.append(
            f"|{area}|{sum(c.values())}|{c['sufficient for stated levels']}|{c['potentially below']}|{c['presentation']}|{c['confirmed gap']}|{c['unknown']}|"
        )
    lines.extend(["## Inventory", listing(rows), "## Evidence and uncertainty"])
    for r in rows:
        if r["evidence"] or r["notes"] or r["confirmed"]:
            lines.append(detail(r).replace("\n", "  \n"))
    return "\n\n".join(lines).replace("|\n\n|", "|\n|")


def refresh() -> None:
    folder = inv.ROOT / "cvs"
    cvs = {p.name: p.read_text(encoding="utf-8") for p in sorted(folder.glob("*.txt"))}
    terms = inv.ROOT / "terms.txt"
    extra = terms.read_text().splitlines() if terms.exists() else []
    profile = load_profile(Path("private/profile.toml"))
    s = load()
    with inv.connection(write=True, init=True) as db:
        inv.refresh(db, profile, cvs, extra, s)
        print(
            f"{s.stamp} · {len(s.posts)} postings · {len(entries(db))} skills · {len(cvs)} CVs"
        )


def interactive(rows: list[Row]) -> None:
    print(SCALE)
    for r in rows:
        print(detail(r))
        level = (
            input("Current level [enter accepts estimate, s skips, q quits] ")
            .strip()
            .lower()
        )
        if level == "q":
            break
        if level == "s":
            continue
        target = input("Target [enter keeps, clear removes] ").strip().lower()
        note = input("Notes [enter keeps] ")
        with inv.connection(write=True) as db:
            latest = inv.row(db, r["id"])
            if any(
                latest.get(k) != r[k]
                for k in (
                    "reviewed",
                    "inferred",
                    "current_level",
                    "target",
                    "notes",
                    "confirmed",
                )
            ):
                raise ValueError("Inventory changed. Restart review.")
            inv.edit(
                db, r["id"], level or r["level"], target or None, note or None, True
            )
        print("Saved.")


def main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(prog="python -m job_scout skills", epilog=SCALE)
    cmds = parser.add_subparsers(dest="cmd", required=True)
    cmds.add_parser("refresh")
    for cmd in ("profile", "review", "gaps"):
        sub = cmds.add_parser(cmd)
        sub.add_argument("--category", choices=AREAS)
        sub.add_argument("--family")
        sub.add_argument("--search")
        status = sub.add_mutually_exclusive_group()
        status.add_argument("--confirmed", action="store_true")
        status.add_argument("--unconfirmed", action="store_true")
        sub.add_argument("--level", choices=inv.LEVELS)
        sub.add_argument("--cv", choices=STATES)
        sub.add_argument("--details", action="store_true")
        sub.add_argument("--json", action="store_true")
        sub.add_argument("--top", type=int)
        if cmd == "review":
            sub.add_argument("--edit", action="store_true")
        if cmd == "gaps":
            sub.add_argument("--report", action="store_true")
    for cmd in ("add", "edit", "reconcile", "history"):
        sub = cmds.add_parser(cmd)
        sub.add_argument("name")
        if cmd in ("edit", "add"):
            sub.add_argument("--current", choices=inv.LEVELS)
            sub.add_argument("--target", choices=(*inv.LEVELS, "clear"))
            sub.add_argument("--notes")
            sub.add_argument("--confirm", action="store_true")
            if cmd == "add":
                sub.add_argument("--family", required=True)
    args = parser.parse_args(argv)
    try:
        if args.cmd == "refresh":
            refresh()
        elif args.cmd in ("edit", "add", "reconcile"):
            with inv.connection(write=True) as db:
                if args.cmd == "reconcile":
                    inv.reconcile(db, args.name)
                else:
                    if args.cmd == "add":
                        inv.add(db, args.name, args.family)
                    elif not any(
                        (
                            args.current,
                            args.target,
                            args.notes is not None,
                            args.confirm,
                        )
                    ):
                        parser.error("Specify a change or --confirm")
                    inv.edit(
                        db,
                        args.name,
                        args.current,
                        args.target,
                        args.notes,
                        args.confirm,
                    )
                print("Saved.")
        else:
            with inv.connection() as db:
                if args.cmd == "history":
                    skill = inv.resolve(db, args.name)
                    for event in db.execute(
                        "SELECT * FROM skill_history WHERE skill=? ORDER BY seq",
                        (skill,),
                    ):
                        print(
                            event["at"],
                            event["source"],
                            *[
                                {
                                    k: v
                                    for k, v in json.loads(event[x]).items()
                                    if k
                                    in (
                                        "current_level",
                                        "target",
                                        "inferred",
                                        "confirmed",
                                        "notes",
                                    )
                                }
                                for x in ("previous", "updated")
                            ],
                        )
                    return 0
                if getattr(args, "report", False):
                    print(report(db))
                    return 0
                rows = entries(db, args.category or "all")
            if args.top is not None and args.top < 1:
                parser.error("--top must be positive")
            if args.search:
                term = inv.canonical(args.search)
                rows = [
                    r
                    for r in rows
                    if term in r["id"]
                    or any(
                        key(args.search) in alias and n == r["id"]
                        for alias, n in INDEX.items()
                    )
                ]
            rows = [
                r
                for r in rows
                if (not args.family or r["family"].casefold() == args.family.casefold())
                and (not args.level or args.level == r["level"])
                and (not args.cv or args.cv == r["cv"])
                and (not args.confirmed or r["confirmed"])
                and (
                    not (
                        args.unconfirmed or args.cmd == "review" and not args.confirmed
                    )
                    or not r["confirmed"]
                )
            ]
            if args.cmd == "review":
                rows.sort(key=priority)
            rows = rows[: args.top]
            if getattr(args, "edit", False):
                interactive(rows)
            elif args.json:
                print(json.dumps(rows, indent=2, ensure_ascii=False))
            elif args.details:
                print("\n\n".join(map(detail, rows)))
            else:
                print(listing(rows))
    except (ValueError, sqlite3.Error, OSError) as exc:
        parser.error(str(exc))
    return 0
