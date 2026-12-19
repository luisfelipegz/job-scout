"""Local-only CV draft generation and explicit, append-only human reviews."""

import argparse
import json
import os
import tempfile
from collections.abc import Sequence
from dataclasses import asdict, replace
from datetime import UTC, datetime
from getpass import getpass
from pathlib import Path
from typing import Any, get_args

from .evidence import ExperimentalEvidence, load_evidence
from .experience import (
    CVS,
    VERSION,
    Answer,
    Context,
    Record,
    Review,
    Status,
    extract_cv,
)

ROOT = Path("private/qualification") / VERSION


def _private(path: Path) -> None:
    if (
        any(x.is_symlink() for x in (path, *path.parents))
        or path.stat().st_mode & 0o077
    ):
        raise ValueError("Expected owner-only storage without symlinks")


def _publish(path: Path, data: object) -> None:
    """Publish a complete revision without replacing existing files."""
    _private(path.parent)
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf8") as tmp:
        json.dump(data, tmp, ensure_ascii=False, indent=2, allow_nan=False)
        tmp.flush()
        os.fsync(tmp.fileno())
        os.link(tmp.name, path)


def _read(path: Path) -> dict[str, Any]:
    _private(path)
    data = json.loads(path.read_bytes())
    if not isinstance(data, dict) or data.get("version") != VERSION:
        raise ValueError("Invalid experience revision")
    return data


def _drafts(inventory: ExperimentalEvidence) -> dict[str, Record]:
    records = {}
    seen = set()
    if any(p.is_symlink() for p in (CVS, *CVS.parents)):
        raise ValueError("Unsafe CV directory")
    for path in sorted(CVS.glob("*.txt")):
        for x in extract_cv(path, inventory):
            key = (x.heading.excerpt, x.evidence.excerpt)
            if x.experience_id in records or key in seen:
                raise ValueError("Duplicate experience evidence")
            seen.add(key)
            records[x.experience_id] = Record(x, Review(x.experience_id))
    if not records:
        raise ValueError("No CV sources")
    return records


def _validate(review: Review) -> None:
    if review.status not in get_args(Status) or review.context not in get_args(Context):
        raise ValueError("Invalid review status or context")
    if any(
        v not in get_args(Answer)
        for v in (review.leadership, review.production_deployment)
    ):
        raise ValueError("Invalid experience scope")
    if review.duration_months is not None and (
        type(review.duration_months) is not int or review.duration_months <= 0
    ):
        raise ValueError("Expected positive months or unknown")
    if review.personal_contribution is not None and (
        not isinstance(review.personal_contribution, str)
        or not review.personal_contribution.strip()
    ):
        raise ValueError("Invalid personal statement")
    if review.status != "user-confirmed" and review != Review(
        review.experience_id, status=review.status, reviewed_at=review.reviewed_at
    ):
        raise ValueError("Additional personal claims require confirmation")
    if (
        not review.reviewed_at
        or datetime.fromisoformat(review.reviewed_at).tzinfo is None
    ):
        raise ValueError("Missing review timestamp")


def load(
    inventory: ExperimentalEvidence, *, seed: bool = False
) -> tuple[dict[str, Record], int]:
    records = _drafts(inventory)
    snapshot = {
        "version": VERSION,
        "taxonomy": inventory.taxonomy_version,
        "drafts": [asdict(r) for r in records.values()],
    }
    base = ROOT / "drafts.json"
    if seed:
        for directory in (ROOT.parent, ROOT):
            if directory.is_symlink():
                raise ValueError("Unsafe output directory")
            directory.mkdir(mode=0o700, exist_ok=True)
        if not base.exists():
            if any(ROOT.iterdir()):
                raise ValueError("Unexpected existing library files")
            _publish(base, snapshot)
    # Compare against regenerated records including offsets, hashes and all claims.
    if json.dumps(_read(base), sort_keys=True) != json.dumps(snapshot, sort_keys=True):
        raise ValueError(
            "Source, inventory references or evidence changed. Review before reseeding."
        )
    revisions = sorted(ROOT.glob("review-*.json"))
    for seq, path in enumerate(revisions, 1):
        event = _read(path)
        if event.get("origin") != "manual" or path.name != f"review-{seq:06}.json":
            raise ValueError("Nonconsecutive history")
        review = Review(**event["review"])
        _validate(review)
        row = records.get(review.experience_id)
        if not row or event["source_sha256"] != row.experience.evidence.sha256:
            raise ValueError("Unknown experience or stale review")
        records[review.experience_id] = replace(row, review=review)
    return records, len(revisions)


def save(inventory: ExperimentalEvidence, review: Review, revision: int) -> None:
    records, current = load(inventory)
    if current != revision or review.experience_id not in records:
        raise ValueError("Stale revision or unknown experience")
    updated = replace(review, reviewed_at=datetime.now(UTC).isoformat())
    _validate(updated)
    _publish(
        ROOT / f"review-{current + 1:06}.json",
        {
            "version": VERSION,
            "source_sha256": records[review.experience_id].experience.evidence.sha256,
            "review": asdict(updated),
            "origin": "manual",
        },
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("seed")
    sub.add_parser("verify")
    sub.add_parser("list").add_argument("--status", choices=get_args(Status))
    sub.add_parser("show").add_argument("id")
    review = sub.add_parser("review")
    review.add_argument("id")
    review.add_argument("status", choices=get_args(Status))
    review.add_argument("--context", choices=get_args(Context), default="unknown")
    review.add_argument("--leadership", choices=get_args(Answer), default="unknown")
    review.add_argument("--deployment", choices=get_args(Answer), default="unknown")
    review.add_argument("--months", type=int)
    review.add_argument("--statement", action="store_true")
    args = parser.parse_args(argv)
    try:
        inventory = load_evidence()
        records, revision = load(inventory, seed=args.command == "seed")
        if args.command == "list":
            for k, row in records.items():
                if not args.status or row.review.status == args.status:
                    print(
                        k,
                        row.review.status,
                        row.experience.category,
                        len(row.experience.competencies),
                        "links",
                    )
        elif args.command in ("show", "review"):
            record = records[args.id]
            print(json.dumps(asdict(record), indent=2, ensure_ascii=False))
            if args.command == "review":
                statement = (
                    getpass("Personal contribution (private): ")
                    if args.statement
                    else None
                )
                decision = Review(
                    args.id,
                    args.status,
                    args.context,
                    args.deployment,
                    args.leadership,
                    args.months,
                    statement,
                )
                if (
                    input("Save a full replacement review? Type yes to confirm: ")
                    != "yes"
                ):
                    return 1
                save(inventory, decision, revision)
                print("Review saved")
        else:
            print(len(records), "verified records,", revision, "review events")
    except (ValueError, KeyError, TypeError, OSError, EOFError):
        print(
            "Verification failed. Check IDs, source integrity, permissions and review fields."
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
