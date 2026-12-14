"""List configured public boards in configuration order."""

import argparse
import sys
import time
from pathlib import Path

import httpx

from job_scout.config import load_companies
from job_scout.providers import PROVIDERS
from job_scout.providers.common import failure


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="List public job boards.")
    parser.add_argument("--config", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        companies = load_companies(args.config)
    except ValueError as error:
        parser.error(str(error))
    incomplete = total = 0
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
                print(f"{index}. {job.title} | {job.location or 'Unknown location'}")
                print(f"   {job.url}")
            for message in result.errors:
                print(f"{label}: {message}", file=sys.stderr)
            print(
                f"{company.provider} | {result.status} | received {result.received_count} | valid {len(result.jobs)} | invalid {result.invalid_count}"
            )
            total += len(result.jobs)
            incomplete += result.status != "complete"
    print(f"Boards {len(companies)} | incomplete {incomplete} | postings {total}")
    return int(incomplete > 0)


if __name__ == "__main__":
    raise SystemExit(main())
