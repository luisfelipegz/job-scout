"""Offline diagnostics. Only passive export initializes the local lifecycle schema."""

import argparse
import csv
import json
import sqlite3
from contextlib import closing
from dataclasses import asdict
from pathlib import Path
from typing import Any

from job_scout.daily import load_settings
from job_scout.models import JobPosting

from . import dataset as data
from .diagnostics import AS_OF, explain
from .experiments import trial
from .metrics import Point, measure
from .report import markdown


def evaluate(
    db: sqlite3.Connection,
    labels: list[data.Label],
    jobs: dict[int, JobPosting],
    compare: bool,
) -> dict[str, Any]:
    settings = load_settings(
        argparse.Namespace(
            profile=Path("private/profile.toml"),
            search=Path("private/search.toml"),
            priority=None,
        )
    )
    rows = []
    variants = ("A", "B", "C") if compare else ("A",)
    pools: dict[str, list[Point]] = {"review": []}
    for label in labels:
        key = label.job_id
        current = settings.assess(jobs[key])
        if current.fit.version != "fit-v3":
            raise ValueError("Expected production fit-v3")
        info = explain(db, key, current, settings)
        areas = tuple(info["areas"])
        pools["review"].append(Point(key, label.user_rating, -label.review_rank, areas))
        scores = {}
        for name in variants:
            v, reason = (
                (current, "Production fit-v3")
                if name == "A"
                else trial(current, settings, name)
            )
            scores[name] = {
                "technical": v.fit.score,
                "priority": v.priority.value,
                "reason": reason,
            }
            for field, value in (
                ("technical", v.fit.score),
                ("priority", v.priority.value),
            ):
                pool = pools.setdefault(f"{name} {field}", [])
                if value is not None:
                    pool.append(Point(key, label.user_rating, value, areas))
        rows.append(dict(**asdict(label), **info, scores=scores))
    metrics = {name: measure(points) for name, points in pools.items()}
    del metrics["review"]["by_grade"]
    for r in rows:
        r["ranks"] = {
            name: m["order"].index(r["job_id"]) + 1
            if r["job_id"] in m["order"]
            else None
            for name, m in metrics.items()
        }
    return {
        "as_of": AS_OF.isoformat(),
        "dataset": "reviewed-top30/v1",
        "settings": settings.signature,
        "metrics": metrics,
        "rows": rows,
    }


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="job_scout eval")
    parser.add_argument(
        "action", choices=("validate", "baseline", "compare", "explain", "passive")
    )
    parser.add_argument(
        "--dataset", choices=("reviewed-top30", "h1"), default="reviewed-top30"
    )
    parser.add_argument("--labels", type=Path)
    parser.add_argument("--job-id", type=int)
    parser.add_argument("--import-markdown", type=Path)
    args = parser.parse_args(argv)
    root = data.ROOT
    try:
        if args.action == "passive":
            from job_scout import storage

            from .readiness import build

            if (
                args.import_markdown
                or args.labels
                or args.job_id is not None
                or args.dataset == "h1"
            ):
                parser.error("Passive export uses only the local lifecycle ledger")
            with storage.database() as local:
                print(build(local))
            return 0
        if args.dataset == "h1":
            from . import historical

            if args.action != "compare" or not args.labels or args.import_markdown:
                parser.error("Use eval compare --dataset h1 --labels PATH")
            settings = load_settings(
                argparse.Namespace(
                    profile=Path("private/profile.toml"),
                    search=Path("private/search.toml"),
                    priority=None,
                )
            )
            with closing(
                sqlite3.connect("file:private/h1/sources.sqlite3?mode=ro", uri=True)
            ) as archive:
                print(
                    historical.compare(historical.load(archive, args.labels, settings))
                )
            return 0
        if args.labels:
            parser.error("--labels requires --dataset h1")
        if root.resolve() != Path.cwd() / root:
            raise ValueError("Refusing redirected dataset directory")
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        if any(
            p.is_symlink() or p.stat().st_nlink > 1
            for p in root.iterdir()
            if not p.is_dir() or p.is_symlink()
        ):
            raise ValueError("Refusing redirected files")
        path = root / "labels.csv"
        with closing(
            sqlite3.connect("file:private/job-scout.sqlite3?mode=ro", uri=True)
        ) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA query_only=ON")
            db.execute("BEGIN")
            if args.import_markdown:
                if args.action != "validate":
                    parser.error("Import only with validate")
                data.import_table(args.import_markdown, path, db)
            labels = data.read(path)
            jobs = data.resolve(db, labels)
            data.validate_version(labels, path)
            if args.action == "validate":
                data.export_cases(root / "cases.csv", labels, jobs)
                print(
                    "Validated 30 persistent IDs, employers, titles, grades and snapshot. Mean 2.2667."
                )
                return 0
            result = evaluate(db, labels, jobs, args.action == "compare")
        if args.action == "explain":
            for row in result["rows"]:
                if row["job_id"] == args.job_id:
                    print(json.dumps(row, indent=2, ensure_ascii=False))
                    return 0
            parser.error("Provide a reviewed --job-id")
        report = root / f"{args.action}.md"
        report.write_text(markdown(result), encoding="utf8")
        report.with_suffix(".json").write_text(
            json.dumps(result, indent=2, ensure_ascii=False, sort_keys=True) + "\n",
            encoding="utf8",
        )
        print(report)
        return 0
    except (ValueError, OSError, sqlite3.Error, csv.Error) as exc:
        parser.error(str(exc))
