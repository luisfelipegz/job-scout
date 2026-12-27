"""Read-only, local Gmail registry diagnostics. No mailbox or credential access."""

import argparse
import json
import re
import sqlite3
from collections import Counter
from contextlib import closing
from pathlib import Path
from typing import Any

from gmail_alerts import PARSER, Alert, combine, valid_title
from lead_bank import Submissions

Row = dict[str, Any]


def _legacy_conflict(cards: list[Row]) -> bool:
    """Reconstruct v3's nonempty case-insensitive comparisons before validation."""
    return any(c.get("conflict") for c in cards) or any(
        len({c[field].casefold() for c in cards if c.get(field)}) > 1
        for field in ("title", "employer", "location")
    )


def _safe(value: str) -> str:
    return (
        ""
        if re.search(r"(?i)https?://|@|trk=|utm_|bearer |token=", value)
        else value[:250]
    )


def inspect(
    path: Path, *, latest: bool = False, summary: bool = False
) -> dict[str, Any]:
    counts = Counter(
        dict.fromkeys(
            (
                "extracted_references",
                "unique_posting_ids",
                "valid_titles",
                "missing_titles",
                "invalid_titles",
                "missing_employers",
                "missing_locations",
                "conflicting_references",
                "unique_conflicting_posting_ids",
                "resolved_conflicts",
                "known_postings",
                "application_duplicates",
                "preliminary_recommendations",
                "preliminary_exclusions",
                "unusable_postings",
                "superseded_observations",
            ),
            0,
        )
    )
    report = {
        "scope": f"parser {PARSER} cumulative"
        if latest
        else "all current registry observations, cumulative",
        "counts": counts,
    }
    apps = path.with_name("applications.sqlite3")
    history = Submissions.load(apps) if apps.exists() else None
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='gmail_postings'"
        ).fetchone():
            print("No Gmail registry.")
            return report
        for key, raw, outcome in db.execute(
            "SELECT posting_key,evidence,outcome FROM gmail_postings ORDER BY posting_key"
        ):
            records = list(json.loads(raw).values())
            current = [r for r in records if r.get("parser") == PARSER]
            rows = current if latest else records
            if not rows:
                continue
            counts["unique_posting_ids"] += 1
            previous = [item for c in records for item in c.get("history", [])]
            counts["superseded_observations"] += len(previous)
            active = current or records
            merged = combine(
                [
                    Alert(**{k: v for k, v in c.items() if k != "history"})
                    for c in active
                ]
            )
            conflict = outcome.startswith("Conflicting") or (
                merged.conflict if current else _legacy_conflict(active)
            )
            submitted = outcome == "application duplicate" or bool(
                history and history.matches(merged.employer, merged.title, {key})
            )
            if conflict:
                counts["unique_conflicting_posting_ids"] += 1
            elif (
                current
                and merged.title
                and merged.employer
                and _legacy_conflict(previous)
            ):
                counts["resolved_conflicts"] += 1
            if submitted:
                counts["application_duplicates"] += 1
            if outcome == "known":
                counts["known_postings"] += 1
            elif (
                outcome.startswith("preliminary ")
                and not conflict
                and not submitted
                and merged.title
            ):
                counts["preliminary_recommendations"] += 1
            elif outcome.startswith("excluded"):
                counts["preliminary_exclusions"] += 1
            if not merged.title or outcome.startswith(("Incomplete", "Held")):
                counts["unusable_postings"] += 1
            for c in rows:
                title = c.get("title", "")
                reason = c.get("invalid_reason", "")
                category = (
                    "valid_titles"
                    if valid_title(title)
                    else "invalid_titles"
                    if title or reason
                    else "missing_titles"
                )
                counts["extracted_references"] += 1
                counts[category] += 1
                counts["missing_employers"] += int(not c.get("employer"))
                counts["missing_locations"] += int(not c.get("location"))
                affected = bool(c.get("conflict") or (conflict and c in active))
                counts["conflicting_references"] += int(affected)
                if summary:
                    continue
                match = re.fullmatch(
                    r"https://www\.linkedin\.com/jobs/view/(\d+)", c["url"]
                )
                if affected:
                    reason = "conflicting " + (
                        ", ".join(sorted(c.get("alternatives", {})))
                        or "posting evidence"
                    )
                elif category != "valid_titles":
                    reason = reason or ("invalid title" if title else "missing title")
                elif outcome.startswith(("excluded", "Held")):
                    reason = outcome
                print(
                    json.dumps(
                        {
                            "linkedin_id": match[1] if match else None,
                            "parser": c.get("parser", "legacy"),
                            **{
                                k: _safe(c.get(k, ""))
                                for k in ("title", "employer", "location")
                            },
                            "conflict": affected,
                            "outcome": _safe(outcome),
                            "reason": _safe(reason),
                        },
                        ensure_ascii=False,
                    )
                )
    if summary:
        print(json.dumps(report, indent=2))
    return report


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--latest-parser-only", action="store_true")
    cli.add_argument("--summary", action="store_true")
    args = cli.parse_args()
    inspect(
        Path(__file__).resolve().parent / "private/web/leads.sqlite3",
        latest=args.latest_parser_only,
        summary=args.summary,
    )
