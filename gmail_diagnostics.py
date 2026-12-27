"""Read-only, local Gmail registry diagnostics. No mailbox or credential access."""

import argparse
import json
import re
import sqlite3
from collections import Counter
from contextlib import closing
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from gmail_alerts import PARSER, Alert, combine, posting, valid_title
from gmail_coverage import PROVIDERS
from gmail_coverage import report as coverage_report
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


def posting_id(provider: str, url: str) -> str | None:
    """Return only a provider-scoped public job identifier, never the query string."""
    if provider not in PROVIDERS[:-1]:
        return None
    normalized = posting(url, provider)
    if not normalized:
        return None
    parts = urlsplit(normalized)
    if provider == "glassdoor":
        query = parse_qs(parts.query)
        ids = query.get("jobListingId") or query.get("jl")
        return ids[0] if ids else None
    if provider == "indeed":
        return parse_qs(parts.query).get("jk", [None])[0]
    if provider == "efinancialcareers":
        found = re.search(r"(\d+)/?$", parts.path)
        return (
            found[1]
            if found
            and parts.hostname
            and parts.hostname.endswith("efinancialcareers.com")
            else None
        )
    found = re.fullmatch(
        r"https://(?:www\.linkedin\.com/jobs/view|app\.joinhandshake\.com/stu/jobs)/(\d+)",
        normalized,
    )
    return found[1] if found else None


def providers(path: Path, *, latest: bool = False, detailed: bool = False) -> None:
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        coverage_report(db, latest, detailed)


def inspect(
    path: Path,
    *,
    latest: bool = False,
    summary: bool = False,
    provider: str | None = None,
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
    report: Row = {
        "scope": f"parser {PARSER} cumulative"
        if latest
        else "all current registry observations, cumulative",
        "counts": counts,
    }
    if provider:
        report["provider"] = provider
        report["recorded_run_totals"] = None
        report["exclusion_reasons"] = Counter()
        counts.update(
            dict.fromkeys(
                ("valid_employers", "valid_locations", "duplicate_references"), 0
            )
        )
    if provider == "glassdoor":
        counts.update(
            dict.fromkeys(
                (
                    "recovered_references",
                    "unique_recovered_postings",
                    "unique_complete_undisputed",
                    "references_with_compensation",
                    "unique_with_compensation",
                    "unique_with_title",
                    "unique_with_employer",
                    "unique_with_location",
                    "unique_missing_title",
                    "unique_missing_employer",
                    "unique_missing_location",
                ),
                0,
            )
        )
    apps = path.with_name("applications.sqlite3")
    history = Submissions.load(apps) if apps.exists() else None
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        if (
            provider
            and db.execute(
                "SELECT 1 FROM sqlite_master WHERE name='gmail_coverage_runs'"
            ).fetchone()
        ):
            totals: Counter[str] = Counter()
            for (raw_run,) in db.execute("SELECT summary FROM gmail_coverage_runs"):
                run = json.loads(raw_run)
                if run["status"] == "observed":
                    values = run["counts"].get(provider, {})
                    for field in ("preliminary_evaluations", "priority", "review"):
                        totals[field] += values.get(field, 0)
            if totals:
                report["recorded_run_totals"] = dict(totals)
        if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='gmail_postings'"
        ).fetchone():
            print("No Gmail registry.")
            return report
        for key, raw, outcome in db.execute(
            "SELECT posting_key,evidence,outcome FROM gmail_postings ORDER BY posting_key"
        ):
            records = list(json.loads(raw).values())
            if provider:
                records = [r for r in records if r.get("platform") == provider]
            current = [r for r in records if r.get("parser") == PARSER]
            rows = current if latest else records
            if not rows:
                continue
            counts["unique_posting_ids"] += 1
            if provider:
                counts["duplicate_references"] += len(rows) - 1
                counts["valid_employers"] += sum(bool(r.get("employer")) for r in rows)
                counts["valid_locations"] += sum(bool(r.get("location")) for r in rows)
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
            if provider:
                reason_group = (
                    "application duplicate"
                    if submitted
                    else "conflicting evidence"
                    if conflict
                    else "missing or invalid title"
                    if not merged.title
                    else next(
                        (
                            label
                            for label in (
                                "known",
                                "Held",
                                "excluded by preliminary screening",
                                "Incomplete",
                            )
                            if outcome.startswith(label)
                        ),
                        "",
                    )
                )
                if reason_group:
                    report["exclusion_reasons"][reason_group] += 1
            if provider in {"indeed", "glassdoor"}:
                for field in ("title", "employer", "location"):
                    present = bool(getattr(merged, field))
                    counts[f"unique_with_{field}"] += int(present)
                    counts[f"unique_missing_{field}"] += int(not present)
                if provider == "glassdoor":
                    recovered = sum(
                        bool(item.get("glassdoor_recovered")) for item in rows
                    )
                    counts["recovered_references"] += recovered
                    counts["unique_recovered_postings"] += int(bool(recovered))
                    counts["references_with_compensation"] += sum(
                        bool(item.get("salary")) for item in rows
                    )
                    counts["unique_with_compensation"] += int(bool(merged.salary))
                else:
                    recovered = 0
                    for item in rows:
                        old = item.get("history", [])
                        if (
                            item.get("indeed_version")
                            and old
                            and any(
                                not old[-1].get(f) and item.get(f)
                                for f in ("employer", "location")
                            )
                        ):
                            recovered += 1
                    counts["references_with_recovered_fields"] += recovered
                    counts["unique_with_recovered_fields"] += int(bool(recovered))
                counts["unique_complete_undisputed"] += int(
                    bool(
                        merged.title
                        and merged.employer
                        and merged.location
                        and not conflict
                    )
                )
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
                            "provider": c.get("platform")
                            if c.get("platform") in PROVIDERS
                            else "unknown",
                            "posting_id": posting_id(c.get("platform", ""), c["url"]),
                            "linkedin_id": match[1] if match else None,
                            "parser": c.get("parser", "legacy"),
                            **{
                                k: _safe(c.get(k, ""))
                                for k in ("title", "employer", "location")
                            },
                            **(
                                {
                                    "employment_type": _safe(
                                        c.get("employment_type", "")
                                    ),
                                    "compensation": _safe(c.get("salary", "")),
                                    "provider_version": c.get(
                                        "ef_version"
                                        if provider == "efinancialcareers"
                                        else f"{provider}_version",
                                        0,
                                    ),
                                    "conflicting_fields": sorted(
                                        c.get("alternatives", {})
                                    ),
                                }
                                if provider
                                in {"efinancialcareers", "indeed", "glassdoor"}
                                else {}
                            ),
                            **(
                                {"recovered": bool(c.get("glassdoor_recovered"))}
                                if provider == "glassdoor"
                                else {}
                            ),
                            "conflict": affected,
                            "outcome": _safe(outcome),
                            "reason": _safe(reason),
                        },
                        ensure_ascii=False,
                    )
                )
    if summary or provider:
        print(json.dumps(report, indent=2))
    return report


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--latest-parser-only", action="store_true")
    cli.add_argument("--summary", action="store_true")
    cli.add_argument("--provider", choices=PROVIDERS[:-1])
    cli.add_argument("--providers", action="store_true")
    cli.add_argument("--latest-run", action="store_true")
    cli.add_argument("--detailed", action="store_true")
    args = cli.parse_args()
    if args.provider:
        if args.providers or args.latest_run or (args.detailed and args.summary):
            cli.error("Use --provider with --summary or --detailed")
        inspect(
            Path(__file__).resolve().parent / "private/web/leads.sqlite3",
            latest=args.latest_parser_only,
            summary=not args.detailed,
            provider=args.provider,
        )
        raise SystemExit
    if args.providers:
        providers(
            Path(__file__).resolve().parent / "private/web/leads.sqlite3",
            latest=args.latest_run,
            detailed=args.detailed,
        )
        raise SystemExit
    if args.detailed or args.latest_run:
        cli.error("--latest-run and --detailed require --providers")
    inspect(
        Path(__file__).resolve().parent / "private/web/leads.sqlite3",
        latest=args.latest_parser_only,
        summary=args.summary,
    )
