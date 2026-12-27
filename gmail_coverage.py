"""Private, aggregate-only Gmail run reports. Never persist headers or message IDs."""

import hashlib
import json
import secrets
import sqlite3
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

PROVIDERS = (
    "linkedin",
    "indeed",
    "glassdoor",
    "efinancialcareers",
    "handshake",
    "unknown",
)
FIELDS = (
    "candidates",
    "examined",
    "skipped",
    "deferred",
    "parsed",
    "references",
    "duplicates",
    "preliminary",
    "full",
    "priority",
    "review",
    "errors",
    "sender",
    "subject",
    "authentication",
    "outside_window",
    "oversize",
    "unsupported",
    "no_urls",
    "invalid_cards",
    "repeated_rejections",
    "conflicts",
    "application_duplicates",
    "preliminary_evaluations",
    "full_evaluations",
    "recovered_refs",
)
REJECTIONS = {"sender", "subject", "authentication", "outside_window", "oversize"}


@dataclass
class Coverage:
    status: str = "observed"
    requests: int = 0
    pages: int = 0
    more_pages: bool = False
    elapsed_ms: int = 0
    time_limit: bool = False
    retries: int = 0
    counts: dict[str, dict[str, int]] = field(default_factory=dict)
    # A private random salt and one-way fingerprints permit repeat detection.
    salt: str = field(default_factory=lambda: secrets.token_hex(16))
    observations: dict[str, list[str]] = field(default_factory=dict)

    def fingerprint(self, key: str) -> str:
        return hashlib.sha256((self.salt + key).encode()).hexdigest()

    def add(self, provider: str, metric: str, n: int = 1) -> None:
        counters = self.counts.setdefault(
            provider if provider in PROVIDERS else "unknown", {}
        )
        counters[metric] = counters.get(metric, 0) + n

    def observe(
        self, key: str, provider: str, outcome: str, prior: dict[str, list[str]]
    ) -> None:
        tag = self.fingerprint(key)
        if outcome in REJECTIONS and prior.get(tag, ["", ""])[1] in REJECTIONS:
            self.add(provider, "repeated_rejections")
        self.observations[tag] = [provider, outcome]
        for field_name in ("candidates", "examined", outcome):
            self.add(provider, field_name)

    @classmethod
    def load(cls, db: sqlite3.Connection) -> tuple["Coverage", dict[str, list[str]]]:
        if db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='gmail_coverage_runs'"
        ).fetchone():
            row = db.execute(
                "SELECT salt FROM gmail_coverage_runs ORDER BY run DESC LIMIT 1"
            ).fetchone()
            if row:
                return cls(salt=row[0]), {
                    tag: [p, o]
                    for tag, p, o in db.execute(
                        "SELECT tag,provider,outcome FROM gmail_coverage_seen"
                    )
                }
        return cls(), {}

    def save(self, db: sqlite3.Connection, parser: int) -> None:
        db.execute("""CREATE TABLE IF NOT EXISTS gmail_coverage_runs(
        run INTEGER PRIMARY KEY, recorded TEXT, parser INTEGER, salt TEXT, summary TEXT)""")
        db.execute("""CREATE TABLE IF NOT EXISTS gmail_coverage_seen(
        tag TEXT PRIMARY KEY, provider TEXT, outcome TEXT)""")
        row = db.execute(
            "SELECT salt FROM gmail_coverage_runs ORDER BY run DESC LIMIT 1"
        ).fetchone()
        salt = row[0] if row else self.salt
        if salt == self.salt:
            db.executemany(
                "INSERT OR REPLACE INTO gmail_coverage_seen VALUES (?,?,?)",
                [(tag, p, o) for tag, (p, o) in self.observations.items()],
            )
        used = sum(c.get("examined", 0) for c in self.counts.values())
        summary = {
            "status": self.status,
            "counts": self.counts,
            "elapsed_ms": self.elapsed_ms,
            "requests": self.requests,
            "pages": self.pages,
            "more_pages": self.more_pages,
            "used": used,
            "message_limit": used >= 20,
            "time_limit": self.time_limit,
            "pagination_limit": self.pages == 3 and self.more_pages,
            "retries": self.retries,
        }
        db.execute(
            "INSERT INTO gmail_coverage_runs(recorded,parser,salt,summary) VALUES(?,?,?,?)",
            (datetime.now(UTC).isoformat(), parser, salt, json.dumps(summary)),
        )


def report(
    db: sqlite3.Connection, latest: bool = False, detailed: bool = False
) -> None:
    runs = []
    if db.execute(
        "SELECT 1 FROM sqlite_master WHERE name='gmail_coverage_runs'"
    ).fetchone():
        runs = db.execute(
            "SELECT run,recorded,parser,summary FROM gmail_coverage_runs ORDER BY run DESC"
            + (" LIMIT 1" if latest else "")
        ).fetchall()
    totals: dict[str, Counter[str]] = {p: Counter() for p in PROVIDERS}
    limits: Counter[str] = Counter()
    observed = 0
    print("Latest run" if latest else "Cumulative recorded history", len(runs), "runs")
    for number, stamp, parser, raw in runs:
        data: dict[str, Any] = json.loads(raw)
        status = data["status"]
        if detailed or latest:
            print(f"Run {number} {stamp} parser {parser} {status}")
        if status != "observed":
            limits["worker_timeout"] += int(status == "worker time limit")
            continue
        if data["message_limit"]:
            limits["linkedin_slots"] += (
                data["counts"].get("linkedin", {}).get("examined", 0)
            )
            limits["other_deferred"] += sum(
                data["counts"].get(p, {}).get("deferred", 0)
                for p in PROVIDERS
                if p not in {"linkedin", "unknown"}
            )
            limits["unattributed"] += (
                data["counts"].get("unknown", {}).get("deferred", 0)
            )
        observed += 1
        for p in PROVIDERS:
            totals[p].update(data["counts"].get(p, {}))
        for metric in (
            "used",
            "requests",
            "elapsed_ms",
            "pages",
            "message_limit",
            "time_limit",
            "pagination_limit",
            "more_pages",
            "retries",
        ):
            limits[metric] += data[metric]
    if observed:
        print(
            f"Shared allowance {limits['used']}/{20 * observed} | Gmail API requests {limits['requests']} | Gmail scan {limits['elapsed_ms']} ms | pages {limits['pages']} | recovery candidates {limits['retries']}"
        )
        print(
            "Runs reaching message/time/pagination limits",
            limits["message_limit"],
            limits["time_limit"],
            limits["pagination_limit"],
            "| runs with unread pages",
            limits["more_pages"],
        )
        print(
            "Deferred on fetched pages or retry list",
            sum(c["deferred"] for c in totals.values()),
        )
        if limits["message_limit"]:
            print(
                f"At capacity: LinkedIn used {limits['linkedin_slots']}/{20 * limits['message_limit']} slots; other providers deferred {limits['other_deferred']}; unattributed deferred {limits['unattributed']}."
            )
    if limits["worker_timeout"]:
        print(
            "Worker time limit reached",
            limits["worker_timeout"],
            "runs. Internal scan counters unavailable.",
        )
    if not runs:
        print("No recorded Gmail runs. Earlier provider counts unavailable.")
    if len(runs) != observed or not observed:
        if runs:
            print(
                f"Unavailable runs {len(runs) - observed}. Excluded from provider totals."
            )
        print("A dash means unavailable.")
    for fields in [FIELDS[:12], FIELDS[12:]] if detailed else [FIELDS[:12]]:
        print("provider", *fields, sep="\t")
        for p in PROVIDERS:
            print(p, *(totals[p][k] if observed else "-" for k in fields), sep="\t")
    print(
        "Zero means none observed in this bounded search. Unknown includes unattributed IDs. Unfetched pages and mailbox totals are unknown."
    )
