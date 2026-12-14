"""Publication provenance and bounded, time-dependent daily ordering."""

import math
import sqlite3
import tomllib
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from job_scout.models import JobPosting
from job_scout.providers.common import date

SCHEMA = """
CREATE TABLE IF NOT EXISTS publication(
 job INTEGER PRIMARY KEY REFERENCES jobs,
 original TEXT, last_published TEXT, modified TEXT,
 provenance TEXT NOT NULL, confidence TEXT NOT NULL
);
"""


@dataclass(frozen=True)
class Freshness:
    max_bonus: float = 5
    asap_hours: int = 72


DEFAULT = Freshness()


def load(path: Path | None = None) -> Freshness:
    if path is None:
        path = Path("private/freshness.toml")
        if not path.exists():
            return Freshness()
    with path.open("rb") as stream:
        data = tomllib.load(stream)
    table = data.get("freshness")
    if (
        set(data) != {"freshness"}
        or not isinstance(table, dict)
        or set(table) - {"max_bonus", "asap_hours"}
    ):
        raise ValueError("Expected [freshness] with max_bonus and asap_hours.")
    bonus = table.get("max_bonus", 5)
    hours = table.get("asap_hours", 72)
    if (
        type(bonus) not in (int, float)
        or not 0 <= bonus <= 10
        or not math.isfinite(bonus)
    ):
        raise ValueError("max_bonus must be between 0 and 10.")
    if type(hours) is not int or not 0 <= hours <= 72:
        raise ValueError("asap_hours must be an integer from 0 to 72.")
    return Freshness(bonus, hours)


def observe(
    db: sqlite3.Connection,
    key: int,
    job: JobPosting,
    first_seen: str,
    stamp: str,
    run: int | None,
) -> None:
    """Keep original evidence through missing fields, edits and reopenings."""
    old = db.execute("SELECT * FROM publication WHERE job=?", (key,)).fetchone()
    original = old["original"] if old else None
    latest = old["last_published"] if old else None
    modified = old["modified"] if old else None
    source = old["provenance"] if old else "unavailable"
    confidence = old["confidence"] if old else "unknown"
    seen = datetime.fromisoformat(stamp)
    if job.updated_at and job.updated_at.tzinfo and job.updated_at <= seen:
        modified = job.updated_at.astimezone(UTC).isoformat()
    published = job.published_at
    if published and published.tzinfo and published <= seen:
        value = published.astimezone(UTC).isoformat()
        if job.source == "greenhouse":
            source = "Greenhouse first_published"
            if published > datetime.fromisoformat(first_seen) or (
                original and original != value
            ):
                confidence = "conflicting"
            elif confidence != "conflicting":
                original = value
                confidence = "high"
        elif job.source == "ashby":
            source = "Ashby publishedAt (last only)"
            if (
                latest
                and published > datetime.fromisoformat(latest)
                and run is not None
            ):
                db.execute(
                    """INSERT INTO events(job,at,run,kind,note) VALUES(?,?,?,'republished',?)""",
                    (
                        key,
                        stamp,
                        run,
                        f"Ashby last publication advanced from {latest} to {value}",
                    ),
                )
            if not latest or published > datetime.fromisoformat(latest):
                latest = value
    values = (original, latest, modified, source, confidence)
    if old is None or tuple(old)[1:] != values:
        db.execute(
            """INSERT INTO publication VALUES(?,?,?,?,?,?) ON CONFLICT(job) DO UPDATE SET
        original=excluded.original,last_published=excluded.last_published,modified=excluded.modified,
        provenance=excluded.provenance,confidence=excluded.confidence""",
            (key, *values),
        )


@dataclass(frozen=True)
class Recency:
    band: str
    bonus: float
    asap: bool
    detail: str


def assess(row: sqlite3.Row, as_of: datetime, policy: Freshness) -> Recency:
    original = date(row["original"])
    if original is None or row["confidence"] != "high" or original > as_of:
        info = f"Original publication uncertain | {row['provenance']} | confidence {row['confidence']}"
        if row["last_published"]:
            info += f" | last published {row['last_published']}"
        if row["original"]:
            info += f" | recorded first publication {row['original']}"
        return Recency("uncertain", 0, False, info)
    hours = (as_of - original).total_seconds() / 3600
    for limit, band, fraction in (
        (24, "urgent", 1.0),
        (72, "very high", 0.8),
        (168, "high", 0.6),
        (336, "moderate", 0.4),
        (720, "lower", 0.2),
        (math.inf, "low", 0.0),
    ):
        if hours <= limit:
            break
    age = f"{hours:.1f}h" if hours <= 72 else f"{hours / 24:.1f}d"
    detail = f"Published {original.isoformat()} | age {age} | {row['provenance']} | confidence high | freshness {band}"
    asap = (
        row["queue"] == "priority"
        and policy.asap_hours > 0
        and hours <= policy.asap_hours
    )
    if asap:
        detail += f" | Strong priority match published within {policy.asap_hours}h"
    return Recency(band, policy.max_bonus * fraction, asap, detail)
