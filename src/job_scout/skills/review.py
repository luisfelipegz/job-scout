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

from . import cleanup
from . import inventory as inv
from . import taxonomy as tax
from .extract import INDEX, key
from .market import load

Row = dict[str, Any]
COMMANDS = (
    "taxonomy",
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


def annotate(db: sqlite3.Connection, rows: list[Row]) -> None:
    overlay = {o["skill"]: o for o in db.execute("SELECT * FROM skill_overlay")}
    demonstrated = {
        r["id"]
        for r in rows
        if r["level"] in LEVEL
        and (r["confirmed"] or r["cv"] == "strong")
        and not (r["id"] in overlay and overlay[r["id"]]["ambiguous"])
    }
    for r in rows:
        k = r["id"]
        meta = overlay.get(k)
        r.update(
            kind=tax.kind(k),
            general=tax.broad(k),
            relations=tax.links(k),
            legacy=bool(meta and meta["legacy"] and tax.broad(k)),
            unresolved=bool(meta and meta["ambiguous"]),
            examples=json.loads(meta["examples"]) if meta else [],
            exposure=sorted((tax.descendants(k) - {k}) & demonstrated)
            if tax.broad(k)
            else [],
        )
        if r["unresolved"]:
            r["gap"] = "mapping needs review"
        elif r["general"] and r["counts"]:
            r["gap"] = (
                "domain exposure only" if r["exposure"] else "specialization unknown"
            )
        if r["general"] or r["unresolved"]:
            r["presentation"] = []


def overview(rows: list[Row]) -> str:
    lines = []
    for r in sorted(rows, key=lambda r: (r["kind"], r["id"])):
        parents = [b for a, rel, b in tax.EDGES if a == r["id"] and rel == "is_a"]
        lines.append(
            f"- {r['id']} ({r['kind']})"
            + (" within " + ", ".join(parents) if parents else "")
        )
    return "\n".join(lines)


def specific(r: Row) -> bool:
    return not r.get("general") and not r.get("unresolved")


def granular_report(rows: list[Row]) -> str:
    kinds = Counter(r["kind"] for r in rows)
    skills = [r for r in rows if specific(r)]
    confirmed = sum(r["confirmed"] for r in skills)
    legacy = [r for r in rows if r["legacy"]]
    rated = [r for r in legacy if r["level"] != "unknown" or r["confirmed"]]
    differences = [
        r
        for r in rows
        if r["theory"] not in (None, "unknown")
        and r["level"] != "unknown"
        and r["level"] != r["theory"]
    ]
    unresolved = [r["id"] for r in rows if r["unresolved"]]
    lines = [
        f"# {tax.VERSION} · specialized inventory",
        f"{len(rows)} records · {kinds['domain']} domains · {kinds['subdomain']} subdomains · {len(skills)} specific competencies (including standalone custom entries) · {len(unresolved)} unresolved.",
        f"{len(legacy)} broad legacy records including {len(rated)} rated or confirmed. Specific competencies confirmed {confirmed}, unconfirmed {len(skills) - confirmed}.",
        "## General assessments for optional clarification",
        listing(rated),
        "Unresolved mappings — " + (", ".join(unresolved) or "none"),
        f"## Practical and theoretical differences ({len(differences)})",
        listing(differences),
        "## Direct requirement examples",
    ]
    for k in (
        "machine learning",
        "deep learning",
        "monte carlo",
        "geant4",
        "model deployment",
        "pytorch",
        "random forests",
    ):
        for r in rows:
            if r["id"] == k and r["examples"]:
                e = r["examples"][0]
                lines.append(
                    f"- {k} · #{e['job']} · {e['kind']} ({e['confidence']}) · {r['gap']} — {e['excerpt']}"
                )
    lines.extend(
        [
            "## Relationships",
            "\n".join(f"- {a} {rel} {b}" for a, rel, b in tax.EDGES),
            "## Taxonomy",
            overview(rows),
            "Broad descriptions leave the intended specialty uncertain. Only direct mentions count. Extracted wording can include alternatives, flattened headings and incidental tasks. Theory is self-reported only. Missing evidence cannot establish a deficit.",
        ]
    )
    return "\n\n".join(lines)


def entries(db: sqlite3.Connection, area: str = "all") -> list[Row]:
    cvs = json.loads(db.execute("SELECT cvs FROM skill_meta").fetchone()[0])
    rows = []
    inactive = cleanup.archived(db)
    for raw in db.execute("SELECT * FROM skill_inventory ORDER BY id"):
        if raw["id"] in inactive:
            continue
        r = dict(raw)
        evidence = json.loads(r["evidence"])
        documents = {
            name: evidence.get(name, {}).get("status", "absent") for name in cvs
        }
        cv = min(documents.values(), key=STATES.index, default="unavailable")
        level = r["current_level"] or r["inferred"]
        demand = json.loads(r["demand"])
        counts = demand.get(area, {})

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
    if db.execute("SELECT version FROM skill_meta").fetchone()[0] == 2:
        annotate(db, rows)
    return [r for r in rows if area == "all" or r["counts"]]


def detail(r: Row) -> str:
    n = r["counts"]
    lines = [
        f"{r['name']} [{r['id']}] · {r['family']} · {r['gap']}",
        f"Current {r['level']} ({'confirmed' if r['confirmed'] else 'draft' if r['current_level'] else 'estimate'}) · target {r['target'] or 'unset'} · reviewed {r['reviewed'] or 'never'}",
        f"Inferred {r['inferred']} ({r['confidence']}) · CV {r['cv']} · notes {r['notes']}",
        f"Demand {n.get('total', 0)} · required {n.get('required', 0)} · preferred {n.get('preferred', 0)} · recommended {n.get('recommended', 0)} · actionable {n.get('actionable', 0)} · uncertain {n.get('uncertain', 0)} · explicit mandatory levels {n.get('levels', {})}",
    ]
    if "kind" in r:
        lines.append(
            f"{r['kind']} · theory {r['theory'] or 'unset'} ({'confirmed' if r['theory_confirmed'] else 'unconfirmed'}) · theory target {r['theory_target'] or 'unset'}"
        )
        lines.extend(r["relations"])
        if r["exposure"]:
            lines.append("Exposure only via " + ", ".join(r["exposure"]))
        for e in r["examples"]:
            lines.append(
                f"#{e['job']} · {e['kind']} ({e['confidence']}) — {e['excerpt']}"
            )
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
        "|Skill|Family|Kind|Practical|Target|Theory|Theory target|Source|CV|Demand|Required|Preferred|Recommended|Actionable|Comparison|",
        "|---|" + "---|" * 14,
    ]
    for r in rows:
        n = r["counts"]
        vals = [
            r["name"],
            r["family"],
            r.get("kind", "—"),
            r["level"],
            r["target"] or "—",
            (r.get("theory") or "—") + (" ✓" if r.get("theory_confirmed") else ""),
            r.get("theory_target") or "—",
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


def report(db: sqlite3.Connection, granular: bool = False) -> str:
    meta = db.execute("SELECT * FROM skill_meta").fetchone()
    rows = entries(db)
    queue = sorted(
        (r for r in rows if not r["confirmed"] and specific(r)), key=priority
    )
    cv = Counter(r["cv"] for r in rows)
    inferred = sum(r["inferred"] != "unknown" and not r["current_level"] for r in rows)
    lines = [
        "# Private skill inventory",
        f"{meta['snapshot']} · {meta['taxonomy']} · CV files {meta['cvs']}",
        f"{len(rows)} skills including {sum(r['custom'] for r in rows)} candidate-only. Confirmed {sum(r['confirmed'] for r in rows)}, draft {sum(bool(r['current_level']) and not r['confirmed'] for r in rows)}, unconfirmed estimates {inferred}, unknown proficiency {sum(r['level'] == 'unknown' for r in rows)}.",
        f"Best CV evidence — strong {cv['strong']}, partial {cv['partial']}, absent {cv['absent']}, unavailable {cv['unavailable']}.",
        f"Confirmed gaps {sum(r['gap'] == 'confirmed gap' for r in rows)}. Confirmed skills with presentation gaps {sum(bool(r['presentation']) for r in rows)}.",
        "Profile and CV estimates have no confirmation until you review them. A sufficient comparison covers only explicitly stated mandatory levels. It cannot establish job eligibility.",
        "Only supplied text variants count. Profile levels are unconfirmed imports. Missing keywords prove no deficit. Unknown comparisons include jobs without explicit levels. Counts overlap across areas.",
        "## Review first",
        "This orders questions, not learning investments.",
        listing(queue[:20]),
        "## Demand comparisons",
        "Specific competencies with direct demand. General and unresolved entries are excluded.",
        "|Area|Skills|Sufficient for explicit levels|Potentially below|Presentation|Confirmed gap|Unknown|",
        "|---|---|---|---|---|---|---|",
    ]
    for area in ("all", *AREAS):
        c = Counter(r["gap"] for r in entries(db, area) if r["counts"] and specific(r))
        lines.append(
            f"|{area}|{sum(c.values())}|{c['sufficient for stated levels']}|{c['potentially below']}|{c['presentation']}|{c['confirmed gap']}|{c['unknown']}|"
        )
    lines.extend(["## Inventory", listing(rows), "## Evidence and uncertainty"])
    for r in rows:
        if r["evidence"] or r["notes"] or r["confirmed"] or r.get("theory"):
            lines.append(detail(r).replace("\n", "  \n"))
    if granular:
        lines.insert(0, granular_report(rows))
    return "\n\n".join(lines).replace("|\n\n|", "|\n|")


def refresh(granular: bool = False) -> None:
    folder = inv.ROOT / "cvs"
    cvs = {p.name: p.read_text(encoding="utf-8") for p in sorted(folder.glob("*.txt"))}
    terms = inv.ROOT / "terms.txt"
    extra = terms.read_text().splitlines() if terms.exists() else []
    profile = load_profile(Path("private/profile.toml"))
    s = load()
    with inv.connection(write=True, init=True, granular=granular) as db:
        inv.refresh(db, profile, cvs, extra, s)
        print(
            f"{s.stamp} · {len(s.posts)} postings · {len(entries(db))} skills · {len(cvs)} CVs"
        )


def interactive(rows: list[Row], theory_only: bool = False) -> None:
    print(SCALE)
    for r in rows:
        print(detail(r))
        prompt = (
            "Theory [enter skips, s skips, q quits] "
            if theory_only
            else "Practical [enter accepts displayed level, s skips, q quits] "
        )
        level = input(prompt).strip().lower()
        if level == "q":
            break
        if level == "s" or (theory_only and not level):
            continue
        target = input("Target [enter keeps, clear removes] ").strip().lower()
        note = input("Notes [enter keeps] ")
        with inv.connection(write=True) as db:
            latest = inv.row(db, r["id"])
            if any(
                latest.get(k) != r.get(k)
                for k in (
                    "theory",
                    "theory_target",
                    "reviewed",
                    "inferred",
                    "current_level",
                    "target",
                    "notes",
                    "confirmed",
                )
            ):
                raise ValueError("Inventory changed. Restart review.")
            if theory_only:
                inv.edit(
                    db,
                    r["id"],
                    notes=note or None,
                    confirm=True,
                    theory=level,
                    theory_target=target or None,
                )
            else:
                inv.edit(
                    db, r["id"], level or r["level"], target or None, note or None, True
                )
        print("Saved.")


def main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(prog="python -m job_scout skills", epilog=SCALE)
    cmds = parser.add_subparsers(dest="cmd", required=True)
    cmds.add_parser("refresh").add_argument("--granular", action="store_true")
    browse = cmds.add_parser("taxonomy")
    browse.add_argument("--domain")
    browse.add_argument("--search")
    for cmd in ("profile", "review", "gaps"):
        sub = cmds.add_parser(cmd)
        sub.add_argument("--granular", action="store_true")
        sub.add_argument("--domain")
        sub.add_argument("--legacy", action="store_true")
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
            sub.add_argument("--theory", action="store_true")
            sub.add_argument("--edit", action="store_true")
        if cmd == "gaps":
            sub.add_argument("--report", action="store_true")
    for cmd in ("add", "edit", "reconcile", "history"):
        sub = cmds.add_parser(cmd)
        sub.add_argument("name")
        if cmd in ("edit", "add"):
            sub.add_argument("--theory", choices=inv.LEVELS)
            sub.add_argument("--theory-target", choices=(*inv.LEVELS, "clear"))
            sub.add_argument("--current", choices=inv.LEVELS)
            sub.add_argument("--target", choices=(*inv.LEVELS, "clear"))
            sub.add_argument("--notes")
            sub.add_argument("--confirm", action="store_true")
            if cmd == "add":
                sub.add_argument("--family", required=True)
    args = parser.parse_args(argv)
    try:
        if args.cmd == "refresh":
            refresh(args.granular)
        elif args.cmd in ("edit", "add", "reconcile"):
            with inv.connection(write=True) as db:
                if args.cmd == "reconcile":
                    inv.reconcile(db, args.name)
                else:
                    if args.cmd == "add":
                        inv.add(db, args.name, args.family)
                    elif not any(
                        (
                            args.theory,
                            args.theory_target,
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
                        args.theory,
                        args.theory_target,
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
                                        "theory",
                                        "theory_confirmed",
                                        "theory_target",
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
                if (
                    args.cmd == "taxonomy"
                    or args.granular
                    or args.domain
                    or args.legacy
                    or getattr(args, "theory", False)
                ) and db.execute("SELECT version FROM skill_meta").fetchone()[0] != 2:
                    raise ValueError("Run skills refresh --granular first")
                if getattr(args, "report", False):
                    print(report(db, args.granular))
                    return 0
                rows = entries(db, getattr(args, "category", None) or "all")
                archived = cleanup.archived(db)
            if args.domain:
                nodes = tax.domain(args.domain)
                rows = [r for r in rows if r["id"] in nodes]
            if args.cmd == "taxonomy":
                print(
                    overview(
                        [
                            r
                            for r in rows
                            if not args.search or inv.canonical(args.search) in r["id"]
                        ]
                    )
                )
                return 0
            if args.legacy:
                rows = [r for r in rows if r.get("legacy") or r.get("unresolved")]
            if args.top is not None and args.top < 1:
                parser.error("--top must be positive")
            if args.search:
                term = inv.canonical(args.search)
                if term == cleanup.TRANSFORMERS and term in archived:
                    term = cleanup.MODELS
                rows = [
                    r
                    for r in rows
                    if term in r["id"]
                    or any(
                        key(args.search) in alias and n == r["id"]
                        for alias, n in INDEX.items()
                    )
                ]
            theory_only = getattr(args, "theory", False)
            flag = "theory_confirmed" if theory_only else "confirmed"
            if args.cmd == "review" and not (args.search or args.legacy):
                rows = [
                    r for r in rows if specific(r) and (r["counts"] or r["evidence"])
                ]
            rows = [
                r
                for r in rows
                if (not args.family or r["family"].casefold() == args.family.casefold())
                and (
                    not args.level
                    or args.level
                    == ((r["theory"] or "unknown") if theory_only else r["level"])
                )
                and (not args.cv or args.cv == r["cv"])
                and (not args.confirmed or r[flag])
                and (
                    not (
                        args.unconfirmed or args.cmd == "review" and not args.confirmed
                    )
                    or not r[flag]
                )
            ]
            if args.cmd == "review":
                rows.sort(key=priority)
            rows = rows[: args.top]
            if getattr(args, "edit", False):
                interactive(rows, theory_only)
            elif args.json:
                print(json.dumps(rows, indent=2, ensure_ascii=False))
            elif args.details:
                print("\n\n".join(map(detail, rows)))
            else:
                print(listing(rows))
    except (ValueError, sqlite3.Error, OSError) as exc:
        parser.error(str(exc))
    return 0
