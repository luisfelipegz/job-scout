"""Offline paired diagnostic on historical pilot observations, never on application stages."""

import csv
import json
import sqlite3
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from job_scout import storage
from job_scout.calibration.metrics import ndcg
from job_scout.calibration.specialist import shadow
from job_scout.daily import Settings
from job_scout.discovery import AREAS, tags
from job_scout.technical import technical_order


@dataclass(frozen=True)
class Pair:
    key: str
    grade: int
    areas: tuple[str, ...]
    production: float | None
    experimental: float | None
    tie: tuple[float, int, str]


def load(db: sqlite3.Connection, path: Path, settings: Settings) -> list[Pair]:
    with path.open(newline="", encoding="utf8") as stream:
        labels = list(csv.DictReader(stream))
    seen: set[int] = set()
    result = []
    excluded = 0
    for label in labels:
        h = label["pilot_id"]
        if not h.startswith("H") or not h[1:].isdigit():
            raise ValueError("Invalid pilot identifier")
        key = -int(h[1:])
        if key in seen or label["source"] != "historical human review":
            raise ValueError("Duplicate ID or invalid provenance")
        seen.add(key)
        jobs = [
            storage.restore(json.dumps(json.loads(raw)["job"]))
            for (raw,) in db.execute(
                "SELECT record FROM observations WHERE day=? AND job=?",
                (label["review_date_folder"], key),
            )
        ]
        matches = [
            j
            for j in jobs
            if (j.url, j.company, j.title)
            == (label["url"], label["employer"], label["title"])
        ]
        if len(matches) != 1:
            raise ValueError(f"Missing or ambiguous observation {h}")
        grade = label["technical_evidence_grade"]
        if not grade:
            excluded += 1
            continue
        if (
            grade not in ("0", "1", "2", "3")
            or grade != label["original_rating"]
            or (grade == "0" and label["eligibility"] == "INELIGIBLE")
        ):
            raise ValueError(f"Review technical evidence for {h}")
        job = matches[0]
        fit = settings.assess(job).fit
        trial, _ = shadow(
            job.description or "",
            settings.profile,
            fit.score,
            any(
                g.startswith("critical:") for g in fit.components["experience"].unknown
            ),
        )
        result.append(
            Pair(
                h,
                int(grade),
                tuple(tags(job)),
                fit.score,
                trial,
                technical_order(job, fit)[1:],
            )
        )
    if len(labels) != 19 or excluded != 3:
        raise ValueError(
            "Expected the complete historical pilot with three withheld grades"
        )
    return result


def compare(rows: list[Pair]) -> str:
    lines = [
        f"Technical grades {len(rows)} | unscored {sum(r.production is None for r in rows)} | scores changed {sum(r.production != r.experimental for r in rows)}",
        "Precision counts grades 2–3. Unscored last. Overlapping groups under five are descriptive only.",
    ]
    for name in ("overall", *AREAS, "untagged"):
        subset = [
            r for r in rows if name == "overall" or name in (r.areas or ("untagged",))
        ]
        n = len(subset)
        k = 10 if n >= 10 else 5
        grades = Counter(r.grade for r in subset)
        line = f"{name} n={n} | grades 0–3 " + "/".join(
            str(grades[i]) for i in range(4)
        )
        if n >= 5 and len(grades) > 1:
            for variant in ("production", "experimental"):

                def order(
                    r: Pair, field: str = variant
                ) -> tuple[float, tuple[float, int, str], str]:
                    score = r.production if field == "production" else r.experimental
                    return (-(score if score is not None else -1), r.tie, r.key)

                ordered = [r.grade for r in sorted(subset, key=order)]
                line += f" | {variant} P@{k} {sum(g >= 2 for g in ordered[:k]) / k:.3f} nDCG@{k} {ndcg(ordered, k):.4f}"
        lines.append(line)
    return "\n".join(lines)
