"""Enroll fresh boards from public feed validation using production checkpoints."""

import argparse
import json
import os
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from job_scout import daily, storage
from job_scout.config import load_companies
from job_scout.expansion.boards import append, select


def main() -> None:
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--limit", type=int, default=1000)
    args = parser.parse_args()
    config = Path("private/config.toml")
    settings = daily.load_settings(
        argparse.Namespace(
            profile=Path("private/profile.toml"),
            search=Path("private/search.toml"),
            priority=None,
        )
    )
    with storage.database() as db:
        cs = select(json.loads(args.directory.read_text()), config)
        print("Validated", len(cs), flush=True)
        if not args.apply:
            return
        append(config, cs[: max(0, args.limit)])
        pending = [
            c
            for c in load_companies(config)
            if c.focused
            and not db.execute(
                "SELECT 1 FROM scans WHERE source=? AND board=? LIMIT 1",
                (c.provider, c.board_id),
            ).fetchone()
        ]
        if pending:
            with ProcessPoolExecutor(max_workers=6) as pool:
                out, status = daily.daily(
                    db, pending, settings, False, first_scan=True, pool=pool
                )
            print(out)
            if status:
                raise ValueError("Check incomplete boards")


if __name__ == "__main__":
    main()
