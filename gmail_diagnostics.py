"""Inspect local extracted fields only. No Gmail client, credentials or network."""

import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path


def inspect(path: Path) -> None:
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='gmail_postings'"
        ).fetchone():
            print("No Gmail registry.")
            return
        for raw, outcome in db.execute(
            "SELECT evidence,outcome FROM gmail_postings ORDER BY posting_key"
        ):
            for card in json.loads(raw).values():
                match = re.fullmatch(
                    r"https://www\.linkedin\.com/jobs/view/(\d+)", card["url"]
                )
                print(
                    json.dumps(
                        {
                            "linkedin_id": match[1] if match else None,
                            "parser": card.get("parser", "legacy"),
                            **{
                                k: card.get(k, "")
                                for k in ("title", "employer", "location")
                            },
                            "conflict": card.get("conflict", False)
                            or outcome.startswith("Conflicting"),
                            "outcome": outcome,
                        },
                        ensure_ascii=False,
                    )
                )


if __name__ == "__main__":
    inspect(Path(__file__).resolve().parent / "private/web/leads.sqlite3")
