"""Controlled source collection, offline reconciliation and blinded review."""

import argparse
import csv
import hashlib
import json
import sqlite3
from collections import Counter
from contextlib import closing
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

from job_scout import storage
from job_scout.calibration.experiments import trial
from job_scout.calibration.specialist import shadow as specialist
from job_scout.daily import load_settings
from job_scout.providers.common import date

from .analysis import Row, metrics, sample, summary
from .identity import identify, merge
from .review import filtered, write_review
from .sources import (
    ROOT,
    SCHEMA,
    SMART,
    Listing,
    candidates,
    capabilities,
    collect,
    config,
    manual,
    normalize,
)


def inputs(db: sqlite3.Connection, day: str) -> tuple[list[tuple[Listing, str]], Row]:
    health: Row = {}
    listings = []
    for source, key, payload, seen in db.execute(
        "SELECT source,key,payload,at FROM pages WHERE day=? ORDER BY source DESC,key",
        (day,),
    ):
        obj = json.loads(payload)
        stats = health.setdefault(source, Counter())
        if key.startswith("index/"):
            stats["index_rows"] += len(obj["content"])
            stats["index_total_" + key.split("/")[1]] = obj["totalFound"]
            continue
        for raw in [obj] if source == SMART else obj["results"]:
            stats["raw"] += 1
            try:
                listing = normalize(
                    source, key.split("/")[1] if source == SMART else "us", raw
                )
            except (ValueError, KeyError, TypeError, AttributeError):
                stats["invalid"] += 1
                continue
            listings.append((listing, seen))
    for source, status, n in db.execute(
        "SELECT source,status,count(*) FROM attempts WHERE day=? GROUP BY source,status",
        (day,),
    ):
        stats = health.setdefault(source, Counter())
        stats["requests"] += n
        stats["success" if status == "200" else "failed"] += n
        stats[status] += n
    links = ROOT / "links.csv"
    if links.exists():
        with links.open(newline="", encoding="utf8") as f:
            for row in csv.DictReader(f):
                listings.append(
                    (
                        manual(row),
                        datetime.fromtimestamp(links.stat().st_mtime, UTC).isoformat(),
                    )
                )
                health.setdefault("manual", Counter())["raw"] += 1
    return listings, health


def analyze(
    db: sqlite3.Connection,
    live: sqlite3.Connection,
    plan: Row,
    day: str,
    shadow: bool,
    *,
    legacy_review: bool = True,
) -> Row:
    settings = load_settings(
        argparse.Namespace(
            profile=Path("private/profile.toml"),
            search=Path("private/search.toml"),
            priority=None,
        )
    )
    access = settings.access
    now = datetime.fromisoformat(day + "T23:59:59+00:00")
    old = []
    items: dict[int, Listing] = {}
    ambiguous = {}
    listings, health = inputs(db, day)
    baseline = set()
    production = set()
    tracked = {
        int(k)
        for state in live.execute("SELECT state FROM sheet_sync")
        for k in json.loads(state[0]).get("links", {})
    }
    if live.execute(
        "SELECT 1 FROM pragma_table_info('jobs') WHERE name='feedback'"
    ).fetchone():
        tracked.update(
            r[0] for r in live.execute("SELECT id FROM jobs WHERE feedback!='unseen'")
        )
    if live.execute(
        "SELECT 1 FROM sqlite_master WHERE name='historical_apps'"
    ).fetchone():
        tracked.update(
            k
            for (k,) in live.execute(
                "SELECT job FROM historical_apps WHERE job IS NOT NULL"
            )
        )
    prior = {
        r[0]
        for r in db.execute(
            "SELECT DISTINCT job FROM observations WHERE day<? AND job<0", (day,)
        )
    }

    for row in live.execute(
        "SELECT j.id,j.last_seen,j.misses,j.posting,j.assessment,j.queue,j.application,p.original,p.confidence FROM jobs j LEFT JOIN publication p ON p.job=j.id ORDER BY id"
    ):
        job = storage.restore(row["posting"])
        seen = date(row["last_seen"])
        recent = (
            seen
            and 0 <= (now - seen).total_seconds() <= 7 * 86400
            and not row["misses"]
        )
        item = Listing(job, "recent" if recent else "unverified", original=job.url)
        key = row["id"]
        baseline.add(key)
        production.add((job.source, job.board_id, job.job_id))
        if not db.execute("SELECT 1 FROM identities WHERE id=?", (key,)).fetchone():
            identify(db, item, row["last_seen"][:10], row["last_seen"], key)
            if key % 100 == 0:
                db.commit()
        data = json.loads(row["assessment"])
        data.update(
            queue=row["queue"], tracked=key in tracked or row["application"] != "none"
        )
        old.append(
            metrics(
                key,
                item,
                data,
                settings,
                access,
                now,
                row["original"],
                row["confidence"],
            )
        )
        if shadow:
            fit = data["fit"]
            unknown = fit.get("components", {}).get("experience", {}).get("unknown", [])
            old[-1]["specialist_trial"] = specialist(
                job.description or "",
                settings.profile,
                fit["score"],
                any(g.startswith("critical:") for g in unknown),
            )
    db.commit()
    for item, stamp in listings:
        stats = health[item.job.source]
        # The same source ID may already have a negative historical pilot ID.
        # Count it only in the live baseline, leaving the archive intact.
        if (item.job.source, item.job.board_id, item.job.job_id) in production:
            stats["duplicates"] += 1
            continue
        key, suspects = identify(db, item, day, stamp)
        if suspects:
            ambiguous[str(key)] = suspects
        if key in baseline or key in items:
            stats["duplicates"] += 1
            if key in items:
                items[key] = merge(items[key], item)
        else:
            items[key] = item
            stats["new"] += 1
    db.commit()
    new = []
    for key, item in items.items():
        version = settings.signature + ("-shadow-D2" if shadow else "")
        content = hashlib.sha256(
            json.dumps(asdict(item), sort_keys=True, default=str).encode()
        ).hexdigest()
        version += ":" + content
        cached = db.execute(
            "SELECT result FROM reports WHERE job=? AND settings=? AND day<=? ORDER BY day DESC LIMIT 1",
            (key, version, day),
        ).fetchone()
        if cached and (saved := json.loads(cached[0])).get("content") == content:
            saved["first_observation"] = key not in prior
            new.append(saved)
            with db:
                db.execute(
                    "INSERT OR IGNORE INTO reports VALUES(?,?,?,?)",
                    (day, key, version, json.dumps(saved)),
                )
            continue
        v = settings.assess(item.job)
        row = metrics(
            key,
            item,
            {"fit": asdict(v.fit), "priority": asdict(v.priority), "queue": v.queue},
            settings,
            access,
            now,
            None,
            "unknown",
        )
        row["content"] = content
        row["model"] = v.fit.version
        row["reasons"] = v.reason
        row["first_observation"] = key not in prior
        row["release"] = item.release
        row["indexed"] = item.indexed
        if shadow:
            row["shadow"] = {}
            for variant in ("B", "C"):
                other, why = trial(v, settings, variant)
                row["shadow"][variant] = (other.fit.score, other.priority.value, why)
            row["specialist_trial"] = specialist(
                item.job.description or "",
                settings.profile,
                v.fit.score,
                any(
                    g.startswith("critical:")
                    for g in v.fit.components["experience"].unknown
                ),
            )
        with db:
            db.execute(
                "INSERT OR IGNORE INTO reports VALUES(?,?,?,?)",
                (
                    day,
                    key,
                    version,
                    json.dumps(row),
                ),
            )
        new.append(row)
    folder = ROOT / day
    folder.mkdir(mode=0o700, exist_ok=True)
    if legacy_review:
        ids = sample([r for r in new if r["first_observation"]])
        if ids:
            write_review(items, ids, folder)
    for source, h in health.items():
        h["errors"] = [
            tuple(r)
            for r in db.execute(
                "SELECT key,status FROM attempts WHERE day=? AND source=? AND status!='200'",
                (day, source),
            )
        ]
        h["first_observed"] = sum(
            r["source"] == source and r["first_observation"] for r in new
        )
        if h["raw"]:
            h["duplicate_pct"] = round(100 * h["duplicates"] / h["raw"], 2)
        h["budget_remaining"] = plan.get(source, {}).get("budget", 0) - h["requests"]
    search = {}
    for board in plan[SMART]["boards"]:
        index = [
            x
            for (payload,) in db.execute(
                "SELECT payload FROM pages WHERE day=? AND source=? AND key LIKE ?",
                (day, SMART, "index/" + board + "/%"),
            )
            for x in json.loads(payload)["content"]
        ]
        detail_count = sum(x.job.board_id == board for x, _ in listings)
        search[board] = {
            "index": len(index),
            "matched_by_area": {
                k: len(candidates(index, {k: v})) for k, v in plan["queries"].items()
            },
            "requested_candidates": len(candidates(index, plan["queries"])),
            "normalized": detail_count,
            "complete_index": len(index)
            == health.get(SMART, {}).get("index_total_" + board),
        }
    result = {
        "coverage": search,
        "date": day,
        "health": health,
        "plan": plan["queries"],
        "capabilities": capabilities(plan),
        "possible_duplicates": ambiguous,
        "before": summary(old),
        "added": summary(new),
        "after": summary(old + new),
        "rows": old + new,
    }
    if not legacy_review:
        folder = folder / "lifecycle"
        if folder.is_symlink():
            raise ValueError("Refusing redirected report folder")
        folder.mkdir(mode=0o700, exist_ok=True)
        for name in ("report.json", "report.md"):
            f = folder / name
            if f.is_symlink() or (f.is_file() and f.stat().st_nlink > 1):
                raise ValueError("Refusing redirected report")
    (folder / "report.json").write_text(
        json.dumps(result, indent=2, sort_keys=True, ensure_ascii=False),
        encoding="utf8",
    )
    (folder / "report.md").write_text(render(result), encoding="utf8")
    return result


def render(result: Row) -> str:
    before, added, after = (result[k] for k in ("before", "added", "after"))
    lines = [
        "# Discovery · " + result["date"],
        "Current employer snapshot plus US pilot details. Last seen within seven days without a miss counts as recent. Only explicit active employer details count as verified. Technical strength ≥80. Relevance means priority or review. Actionable includes cases requiring authorization verification. Release dates never substitute for original publication.",
        "",
        "|Measure|Before|New|After|Change|",
        "|---|---:|---:|---:|---:|",
    ]
    for k in (
        "n",
        "employers",
        "verified",
        "relevant",
        "actionable",
        "strong",
        "strong_actionable",
        "eligible",
        "unknown",
        "preferred",
        "fresh",
        "dated",
        "description",
    ):
        pct = (
            f"{100 * (after[k] - before[k]) / before[k]:+.1f}%"
            if before[k]
            else "undefined"
        )
        lines.append(f"|{k}|{before[k]}|{added[k]}|{after[k]}|{pct}|")
    lines.extend(
        [
            "",
            "|Overlapping tags|Before|After|Growth|New employers|New strong|New actionable|",
            "|---|---:|---:|---:|---:|---:|---:|",
        ]
    )
    for k, c in added["categories"].items():
        n = before["categories"][k]["n"]
        growth = f"{100 * c['n'] / n:.1f}%" if n else "undefined"
        lines.append(
            f"|{k}|{n}|{n + c['n']}|{growth}|{c['employers']}|{c['strong']}|{c['actionable']}|"
        )
    lines.extend(["", "## Strong non-quantitative matches in top 10 / 20 / 50"])
    for name in ("technical", "priority", "diverse"):
        for label in ("before", "after"):
            lines.append(
                f"- {name} {label} — "
                + " / ".join(
                    str(result[label][name][str(n)]["strong_nonquant"])
                    for n in (10, 20, 50)
                )
            )
    lines.extend(
        [
            "",
            "## Requests",
            json.dumps(result["health"], indent=2),
            "## New actionable matches",
        ]
    )
    for r in sorted(
        (r for r in result["rows"] if r["id"] < 0 and r["actionable"]),
        key=lambda r: -r["priority"],
    ):
        lines.append(
            f"- H{-r['id']} [{r['company']} — {r['title']}]({r['url']}) · {r['location']} · {r['fit']} / {r['priority']} · {r['access']}"
        )
    return "\n".join(lines) + "\n"


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="job_scout expand")
    parser.add_argument("--plan", type=Path, default=Path("examples/expansion.toml"))
    parser.add_argument("--collect", action="store_true")
    parser.add_argument("--preference-review", action="store_true")
    parser.add_argument("--shadow", action="store_true")
    parser.add_argument("--day", type=datetime.fromisoformat)
    args = parser.parse_args(argv)
    plan = config(args.plan)
    if args.collect and args.day:
        parser.error("Collect uses the current UTC day")
    day = (args.day or datetime.now(UTC)).date().isoformat()
    if ROOT.resolve() != Path.cwd() / ROOT:
        parser.error("Use a private local folder")
    ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    for path in (
        ROOT / "sources.sqlite3",
        ROOT / day,
        ROOT / day / "report.md",
        ROOT / day / "report.json",
        ROOT / day / "review.md",
        ROOT / day / "review.csv",
    ):
        if path.is_symlink() or (path.is_file() and path.stat().st_nlink > 1):
            parser.error("Refusing redirected pilot files")
    if args.preference_review:
        from job_scout.preferences import load_search

        if args.collect or args.shadow:
            parser.error("Preference review uses only saved results")
        with closing(
            sqlite3.connect("file:private/h1/sources.sqlite3?mode=ro", uri=True)
        ) as archive:
            filtered(archive, ROOT / day, load_search(Path("private/search.toml")))
        return 0
    if args.collect:
        collect(plan)
    with (
        closing(sqlite3.connect(ROOT / "sources.sqlite3")) as db,
        closing(
            sqlite3.connect("file:private/job-scout.sqlite3?mode=ro", uri=True)
        ) as live,
    ):
        live.row_factory = sqlite3.Row
        live.execute("PRAGMA query_only=ON")
        live.execute("BEGIN")
        db.execute("PRAGMA foreign_keys=ON")
        db.executescript(SCHEMA)
        result = analyze(db, live, plan, day, args.shadow, legacy_review=False)
        print(ROOT / day / "lifecycle" / "report.md")
        print(result["health"])
    return 0
