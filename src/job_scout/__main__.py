"""List configured public boards in configuration order."""

import argparse
import sys
import time
from pathlib import Path

import httpx

from job_scout.config import load_companies
from job_scout.eligibility import Status
from job_scout.filtering import Decision, evaluate
from job_scout.preferences import load_search
from job_scout.providers import PROVIDERS
from job_scout.providers.common import failure


def explain(decision: Decision) -> None:
    status = decision.eligibility.status
    action = (
        "FILTERED"
        if decision.exclusions
        else "REVIEW"
        if status == Status.UNKNOWN
        else "RETAINED"
    )
    print(f"   {action} | {status}")
    if not decision.categories:
        print("   Unclassified: insufficient role evidence")
    for category, reason in decision.categories.items():
        print(f"   {category} ({reason})")
    if not decision.eligibility.checks:
        print("   No eligibility checks configured.")
    for check in decision.eligibility.checks:
        print(f"   {check.rule}: {check.status} — {check.reason}")
    for note in decision.notes + decision.exclusions:
        print(f"   {note}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="List public job boards.")
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument(
        "--search", type=Path, help="Private TOML search and eligibility rules"
    )
    parser.add_argument(
        "--all", action="store_true", help="Also show excluded jobs and their reasons"
    )
    try:
        args = parser.parse_args(argv)
        companies = load_companies(args.config)
        search = load_search(args.search) if args.search else None
    except ValueError as error:
        parser.error(str(error))
    incomplete = total = retained = review = 0
    if search:
        print(
            "Configured checks only. Review evidence manually. No legal determination."
        )
    with httpx.Client() as client:
        for position, company in enumerate(companies):
            if position:
                time.sleep(1)
            label = f"{company.name} ({company.provider})"
            print(label)
            try:
                result = PROVIDERS[company.provider](company, client)
            except Exception as exc:  # noqa: BLE001 - isolate each external adapter
                result = failure(f"Unexpected provider failure ({type(exc).__name__}).")
            for index, job in enumerate(result.jobs, 1):
                decision = evaluate(job, search) if search else None
                if decision and decision.exclusions:
                    if not args.all:
                        continue
                else:
                    retained += 1
                    if decision and decision.eligibility.status == Status.UNKNOWN:
                        review += 1
                print(f"{index}. {job.title} | {job.location or 'Unknown location'}")
                print(f"   {job.url}")
                if decision:
                    explain(decision)
            for message in result.errors:
                print(f"{label}: {message}", file=sys.stderr)
            print(
                f"{company.provider} | {result.status} | received {result.received_count} | valid {len(result.jobs)} | invalid {result.invalid_count}"
            )
            total += len(result.jobs)
            incomplete += result.status != "complete"
    print(f"Boards {len(companies)} | incomplete {incomplete} | postings {total}")
    if search:
        print(
            f"Retrieved {total} | retained {retained} | filtered out {total - retained} | eligibility review {review}"
        )
    return int(incomplete > 0)


if __name__ == "__main__":
    raise SystemExit(main())
