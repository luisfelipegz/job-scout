"""Run one configured Greenhouse search."""

import argparse
import sys
from pathlib import Path

import httpx

from job_scout.config import load_company
from job_scout.providers.greenhouse import fetch_jobs


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="List one Greenhouse board.")
    parser.add_argument("--config", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        company = load_company(args.config)
    except ValueError as error:
        parser.error(str(error))
    with httpx.Client() as client:
        result = fetch_jobs(company, client)
    for index, job in enumerate(result.jobs, 1):
        print(f"{index}. {job.title} | {job.location or 'Unknown location'}")
        print(f"   {job.url}")
    for message in result.errors:
        print(message, file=sys.stderr)
    print(
        f"Greenhouse | {result.status} | received {result.received_count} | valid {len(result.jobs)} | invalid {result.invalid_count}"
    )
    return 0 if result.status == "complete" else 1


if __name__ == "__main__":
    raise SystemExit(main())
