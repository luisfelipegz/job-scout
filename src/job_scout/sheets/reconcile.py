"""Read-only tracker matching. Keep history separate from two-way sync bindings."""

import re
import sqlite3
from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import Any

from job_scout import lifecycle, registry, storage
from job_scout.sheets.plan import digest, urlkey, urls


def name(company: str, title: str) -> tuple[str, str]:
    def words(value: str) -> str:
        return " ".join(re.findall(r"[\w+#]+", value.casefold().replace("&", " and ")))

    return words(company), words(title)


@dataclass(frozen=True)
class Match:
    row: int
    job: int | None
    status: str
    candidates: tuple[int, ...]


def match(db: sqlite3.Connection, records: dict[int, list[Any]]) -> list[Match]:
    groups, _ = registry.link(db, persist=False)
    by_url: dict[str, set[int]] = defaultdict(set)
    by_name: dict[tuple[str, str], set[int]] = defaultdict(set)
    for key, raw in db.execute("SELECT id,posting FROM jobs"):
        posting = storage.restore(raw)
        group = groups[key]
        by_name[name(posting.company, posting.title)].add(group)
        url = urlkey(posting.url)
        if url and posting.job_id and posting.job_id in re.split(r"[/#?=&]", url):
            by_url[url].add(group)
    keys = {n: urls(str(row[7])) for n, row in records.items()}
    occurrences = Counter(u for links in keys.values() for u in links)
    provisional = []
    for n, row in records.items():
        names = by_name[name(row[1], row[2])]
        ids = {k for u in keys[n] for k in by_url[u]}
        candidates = tuple(sorted(ids | names))
        job = None
        status = "unmatched"
        if any(occurrences[u] > 1 for u in keys[n]):
            status = "duplicate URL"
        elif len(ids) == 1 and ids <= names:
            job = next(iter(ids))
            status = "verified"
        elif candidates:
            status = "hold"
        provisional.append(Match(n, job, status, candidates))
    totals = Counter(m.job for m in provisional)
    return [
        Match(m.row, None, "duplicate posting", m.candidates)
        if m.job and totals[m.job] > 1
        else m
        for m in provisional
    ]


def reconcile(
    db: sqlite3.Connection, records: dict[int, list[Any]], book: str, save: bool = False
) -> str:
    matches = match(db, records)
    counts = Counter(m.status for m in matches)
    lines = [
        f"Applications {len(records)} | "
        + " | ".join(f"{k} {v}" for k, v in sorted(counts.items()))
    ]
    for m in matches:
        if m.status != "unmatched":
            lines.append(
                f"Row {m.row} | {m.status} | "
                + (f"#{m.job}" if m.job else str(m.candidates))
            )
    if save:
        if not records:
            raise ValueError("Empty tracker. Keeping previous reconciliation.")
        with db:
            if db.execute(
                "SELECT 1 FROM historical_apps WHERE book!=?", (digest(book),)
            ).fetchone():
                raise ValueError("Different tracker. Keeping previous reconciliation.")
            current = [
                tuple(x)
                for x in db.execute("SELECT * FROM historical_apps ORDER BY sheet_row")
            ]
            proposed = []
            for m in sorted(matches, key=lambda m: m.row):
                r = records[m.row]
                proposed.append(
                    (
                        digest(book),
                        m.row,
                        digest([r[0], r[1], r[2], r[7], r[9]]),
                        r[0],
                        r[11],
                        m.job,
                        m.status,
                    )
                )
            if current != proposed:
                db.execute("DELETE FROM historical_apps")
                db.executemany(
                    "INSERT INTO historical_apps VALUES(?,?,?,?,?,?,?)", proposed
                )
                lifecycle.capture_submissions(db)
    return "\n".join(
        lines
        + [
            "Local snapshot saved." if save else "Preview only.",
            "No spreadsheet writes.",
        ]
    )
