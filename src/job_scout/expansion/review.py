"""Derive a blinded worksheet without updating the discovery or review archives."""

import csv
import json
import random
import sqlite3
from pathlib import Path

from job_scout.appointments import appointment
from job_scout.preferences import Search
from job_scout.storage import restore

from .analysis import Row, sample
from .sources import Listing


def write_review(items: dict[int, Listing], ids: list[int], folder: Path) -> None:
    path = folder / "review.csv"
    if path.exists():
        return
    lines = [
        "# Independent review",
        "Grade technical relevance 0–3. Record practical suitability separately.",
    ]
    for key in ids:
        job = items[key].job
        lines.extend(
            [
                f"## H{abs(key)} · {job.company} — {job.title}",
                job.location or "Location unavailable",
                job.url,
                job.description or "Description unavailable",
            ]
        )
    (folder / "review.md").write_text("\n\n".join(lines), encoding="utf8")
    with path.open("x", newline="", encoding="utf8") as stream:
        writer = csv.writer(stream)
        writer.writerow(
            [
                "pilot_id",
                "technical_grade",
                "seniority",
                "geography",
                "eligibility",
                "notes",
            ]
        )
        writer.writerows([[f"H{abs(key)}", "", "", "", "", ""] for key in ids])


def replacements(
    rows: list[Row], original: list[int]
) -> tuple[list[int], dict[int, int]]:
    """Prefer corresponding score bands and overlapping tags within the seeded pool."""
    by_id = {r["id"]: r for r in rows}
    keep = [k for k in original if by_id[k]["appointment"] != "exclude"]
    pool = sample([r for r in rows if r["id"] not in original])
    swaps = {}

    def band(key: int) -> int:
        value = by_id[key]["fit"]
        return int(value >= 50) + int(value >= 80)

    for key in original:
        if key in keep:
            continue
        if not pool:
            raise ValueError("Insufficient independent replacements")
        target = band(key)
        areas = set(by_id[key]["areas"])
        pick = min(
            pool,
            key=lambda k: (
                abs(band(k) - target),
                -len(areas.intersection(by_id[k]["areas"])),
            ),
        )
        pool.remove(pick)
        swaps[key] = pick
    result = keep + list(swaps.values())
    random.Random(713).shuffle(result)
    return result, swaps


def filtered(db: sqlite3.Connection, folder: Path, search: Search) -> None:

    if not search.exclude_institutional_postdocs:
        raise ValueError("Enable the institutional postdoc preference first")
    output = folder / "preference-filtered"
    if output.is_symlink():
        raise ValueError("Refusing redirected output")
    output.mkdir(mode=0o700, exist_ok=True)
    with (folder / "review.csv").open(newline="", encoding="utf8") as file:
        original = [
            -int(row["pilot_id"].removeprefix("H")) for row in csv.DictReader(file)
        ]
    data = json.loads((folder / "report.json").read_text())
    rows = [r for r in data["rows"] if r["id"] < 0]
    jobs = {}
    for key, record in db.execute(
        "SELECT job,record FROM observations WHERE day=? AND job<0", (folder.name,)
    ):
        job = restore(json.dumps(json.loads(record)["job"]))
        jobs[key, job.url] = job
    items = {}
    excluded = []
    for row in rows:
        key = row["id"]
        job = jobs[key, row["url"]]
        if (job.company, job.title) != (row["company"], row["title"]):
            raise ValueError("Pilot identity changed")
        items[key] = Listing(job, row["availability"])
        rule = appointment(job, search)
        row["appointment"] = rule.action
        if rule.action == "exclude":
            excluded.append((key, rule.reason))
    ids, swaps = replacements(rows, original)
    if len(set(ids)) != len(original) or not original:
        raise ValueError("Invalid review identities")
    for name in ("review.md", "review.csv", "exclusions.csv"):
        if (output / name).is_symlink():
            raise ValueError("Refusing redirected output")
    if (output / "review.csv").exists():
        with (output / "review.csv").open(newline="", encoding="utf8") as file:
            if [r["pilot_id"] for r in csv.DictReader(file)] != [f"H{-k}" for k in ids]:
                raise ValueError("Existing worksheet has different IDs. Preserving it.")
    elif (output / "review.md").exists():
        raise ValueError("Review document already exists")
    else:
        write_review(items, ids, output)
    if not (output / "exclusions.csv").exists():
        with (output / "exclusions.csv").open("x", newline="", encoding="utf8") as file:
            writer = csv.writer(file)
            writer.writerow(
                [
                    "pilot_id",
                    "company",
                    "title",
                    "reason",
                    "original_sample",
                    "replacement",
                ]
            )
            for key, reason in excluded:
                job = items[key].job
                writer.writerow(
                    [
                        f"H{-key}",
                        job.company,
                        job.title,
                        reason,
                        key in original,
                        f"H{-swaps[key]}" if key in swaps else "",
                    ]
                )
    print(f"{len(ids)} positions, {len(swaps)} replacements in {output}")
