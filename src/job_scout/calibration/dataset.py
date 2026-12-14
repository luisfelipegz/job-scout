"""Versioned, immutable review labels. Never use operational feedback as grades."""

import csv
import hashlib
import json
import re
import sqlite3
import unicodedata
from collections import Counter
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from job_scout import storage
from job_scout.evaluation import load_cases
from job_scout.models import JobPosting

ROOT = Path("private/reviewed-top30/v1")
MAPPING = "1142e6cd266f704b79cb19d468d41b4a863368f7bfc07397e7a62b82791503d0"
SNAPSHOT = "3888c52b09d0953e5aa917965e700e75bef161dfb4007e703b052604c6a8665f"


@dataclass(frozen=True)
class Label:
    review_rank: int
    job_id: int
    employer: str
    title: str
    snapshot_technical_fit: float
    snapshot_application_priority: float
    user_rating: int
    review_date: str
    source: str
    notes: str


def normalized(value: str) -> str:
    return re.sub(
        r"[\W_]+", " ", unicodedata.normalize("NFKC", value).casefold()
    ).strip()


def read(path: Path) -> list[Label]:
    result = []
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = csv.DictReader(stream, strict=True)
        if rows.fieldnames != list(Label.__annotations__):
            raise ValueError("Unexpected review schema")
        for i, r in enumerate(rows, 1):
            if (
                None in r
                or None in r.values()
                or r["user_rating"] not in ("0", "1", "2", "3")
            ):
                raise ValueError(f"Malformed label or rating at rank {i}")
            label = Label(
                int(r["review_rank"]),
                int(r["job_id"]),
                r["employer"],
                r["title"],
                float(r["snapshot_technical_fit"]),
                float(r["snapshot_application_priority"]),
                int(r["user_rating"]),
                r["review_date"],
                r["source"],
                r["notes"],
            )
            if (
                label.review_rank != i
                or label.job_id <= 0
                or not label.employer.strip()
                or not label.title.strip()
                or label.source != "human"
                or label.notes
                or date.fromisoformat(label.review_date) != date(2026, 12, 14)
                or not all(
                    0 <= v <= 100
                    for v in (
                        label.snapshot_technical_fit,
                        label.snapshot_application_priority,
                    )
                )
            ):
                raise ValueError(f"Invalid review record at rank {i}")
            result.append(label)
    validate(result)
    return result


def validate(labels: list[Label]) -> None:
    if len(labels) != 30 or len({r.job_id for r in labels}) != 30:
        raise ValueError("Expected exactly 30 distinct persistent job IDs")
    counts = Counter(r.user_rating for r in labels)
    if counts != {3: 12, 2: 14, 1: 4} or sum(r.user_rating for r in labels) != 68:
        raise ValueError("Unexpected review distribution or mean")


def validate_version(labels: list[Label], path: Path) -> None:
    pairs = [(r.job_id, r.user_rating) for r in labels]
    if hashlib.sha256(json.dumps(pairs).encode()).hexdigest() != MAPPING:
        raise ValueError(
            "Ordered ID-to-grade assignments differ from reviewed-top30 v1"
        )
    raw = path.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
    if hashlib.sha256(raw).hexdigest() != SNAPSHOT:
        raise ValueError("Historical snapshot differs from reviewed-top30 v1")


def resolve(db: sqlite3.Connection, labels: list[Label]) -> dict[int, JobPosting]:
    errors = []
    jobs = {}
    for label in labels:
        key = label.job_id
        row = db.execute("SELECT posting FROM jobs WHERE id=?", (key,)).fetchone()
        if not row:
            errors.append(f"#{key} missing")
            continue
        job = storage.restore(row[0])
        for field, expected, actual in (
            ("employer", label.employer, job.company),
            ("title", label.title, job.title),
        ):
            if normalized(expected) != normalized(actual):
                errors.append(f"#{key} {field} mismatch")
        jobs[key] = job
    if errors:
        raise ValueError("; ".join(errors))
    return jobs


def export_cases(path: Path, labels: list[Label], jobs: dict[int, JobPosting]) -> None:
    with path.open("w", encoding="utf8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(
            [
                "id",
                "split",
                "title",
                "description",
                "label",
                "origin",
                "location",
                "workplace_type",
            ]
        )
        for r in labels:
            j = jobs[r.job_id]
            writer.writerow(
                [
                    r.job_id,
                    "dev",
                    j.title,
                    j.description,
                    r.user_rating,
                    "human",
                    j.location,
                    j.workplace_type,
                ]
            )
    cases = load_cases(path)
    if [(c.job.job_id, c.grade) for c in cases] != [
        (str(r.job_id), r.user_rating) for r in labels
    ]:
        raise ValueError("Evaluation CSV round trip failed")


def import_table(source: Path, path: Path, db: sqlite3.Connection) -> None:
    """Validate the entire table before publishing an immutable local copy."""
    import tempfile

    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        candidate = Path(tmp) / "labels.csv"
        with candidate.open("w", encoding="utf8", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(list(Label.__annotations__))
            for line in source.read_text(encoding="utf8").splitlines():
                if re.match(r"^\| \d+ \| \d+ \|", line):
                    writer.writerow(
                        [
                            *map(str.strip, line.strip("|").split("|")),
                            "2026-12-14",
                            "human",
                            "",
                        ]
                    )
        labels = read(candidate)
        resolve(db, labels)
        validate_version(labels, candidate)
        if path.exists():
            validate_version(read(path), path)
        else:
            candidate.chmod(0o600)
            path.hardlink_to(candidate)
