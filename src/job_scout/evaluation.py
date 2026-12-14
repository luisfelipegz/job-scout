"""Offline graded evaluation before eligibility or shortlist filters."""

import argparse
import csv
import math
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from job_scout.classification import classify, match
from job_scout.eligibility import Status, assess
from job_scout.models import JobPosting
from job_scout.preferences import Search, load_search
from job_scout.profile import Profile, load_profile
from job_scout.ranking import VERSION, order, score


@dataclass(frozen=True)
class Case:
    job: JobPosting
    grade: int
    split: str
    expected: Status | None
    origin: str


def load_cases(path: Path) -> list[Case]:
    """Validate annotations without reproducing private content in errors."""
    cases = []
    ids = set()
    seen = set()
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream, strict=True)
        required = {"id", "title", "description", "label", "origin"}
        if not required.issubset(reader.fieldnames or []):
            raise ValueError("Expected CSV columns id,title,description,label,origin.")
        for n, row in enumerate(reader, 2):
            if None in row or None in row.values():
                raise ValueError(f"Malformed CSV row {n}.")
            key = row["id"].strip()
            title = row["title"].strip()
            body = row["description"].strip()
            signature = (title.casefold(), " ".join(body.casefold().split()))
            if not key or not title or key in ids or signature in seen:
                raise ValueError(f"Duplicate or missing identity or text in row {n}.")
            ids.add(key)
            seen.add(signature)
            split = row.get("split", "test")
            origin = row["origin"]
            expected = row.get("eligibility", "")
            if (
                row["label"] not in {"0", "1", "2", "3"}
                or split not in {"dev", "test"}
                or origin not in {"synthetic", "human"}
                or (expected and expected not in set(Status))
            ):
                raise ValueError(
                    f"Invalid grade, provenance, eligibility or split in row {n}."
                )
            job = JobPosting(
                "evaluation",
                "offline",
                key,
                "",
                title,
                "",
                location=row.get("location") or None,
                workplace_type=row.get("workplace_type") or None,
                description=body or None,
            )
            cases.append(
                Case(
                    job,
                    int(row["label"]),
                    split,
                    Status(expected) if expected else None,
                    origin,
                )
            )
    if len({c.origin for c in cases}) != 1:
        raise ValueError("Use a nonempty dataset with one label origin.")
    return cases


def metrics(grades: list[int]) -> tuple[float, float]:
    """Use the entire split as the ideal ranking pool."""
    if len(grades) < 10:
        raise ValueError(
            "At least 10 labeled postings per evaluated split are required."
        )

    def dcg(labels: list[int]) -> float:
        return sum(
            (math.pow(2, g) - 1) / math.log2(rank + 2)
            for rank, g in enumerate(labels[:10])
        )

    ideal = dcg(sorted(grades, reverse=True))
    return sum(g >= 2 for g in grades[:10]) / 10, dcg(grades) / ideal if ideal else 0.0


def baseline(job: JobPosting, profile: Profile) -> int:
    body = job.title + " " + (job.description or "")
    return sum(match(body, (keyword,)) is not None for keyword in profile.skills)


def report(cases: list[Case], profile: Profile, search: Search) -> None:
    fits = {}
    counts: Counter[tuple[Status, Status]] = Counter()
    for case in cases:
        job = case.job
        fits[job.job_id] = score(job, classify(job, search), profile)
        if case.expected:
            counts[case.expected, assess(job, search.constraints).status] += 1
    print(
        f"{cases[0].split} | n={len(cases)} | unscored={sum(f.score is None for f in fits.values())}"
    )
    technical = sorted(cases, key=lambda c: order(c.job, fits[c.job.job_id]))
    simple = sorted(cases, key=lambda c: (-baseline(c.job, profile), c.job.job_id))
    for name, ranking in [(VERSION, technical), ("skill-count", simple)]:
        precision, ndcg = metrics([c.grade for c in ranking])
        print(f"{name} Precision@10={precision:.3f} nDCG@10={ndcg:.3f}")
        for label, errors in [
            ("false positives", [c for c in ranking[:10] if c.grade < 2]),
            ("false negatives", [c for c in ranking[10:] if c.grade >= 2]),
        ]:
            print(
                f"  {label}: "
                + (
                    ", ".join(f"{c.job.job_id} (grade {c.grade})" for c in errors)
                    or "none"
                )
            )
    if counts:
        print("Eligibility rows=expected, columns=ELIGIBLE INELIGIBLE UNKNOWN")
        for state in Status:
            print(state, *(counts[state, predicted] for predicted in Status))
        print("Unknown judged ineligible:", counts[Status.UNKNOWN, Status.INELIGIBLE])
    else:
        print("No eligibility labels supplied.")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", type=Path, required=True)
    parser.add_argument("--labels", type=Path, required=True)
    parser.add_argument("--search", type=Path)
    parser.add_argument("--split", choices=["dev", "test", "both"], default="both")
    args = parser.parse_args(argv)
    try:
        profile = load_profile(args.profile)
        search = profile.search(load_search(args.search) if args.search else Search())
        cases = load_cases(args.labels)
        if cases[0].origin == "synthetic":
            print("SYNTHETIC fixture only. No real-world accuracy claim.")
        else:
            print("HUMAN labels (user-declared). Results apply only to this sample.")
        splits = (
            sorted({c.split for c in cases}) if args.split == "both" else [args.split]
        )
        for split in splits:
            subset = [c for c in cases if c.split == split]
            if len(subset) < 10:
                raise ValueError(
                    "Need at least 10 labeled postings in the selected split."
                )
            report(subset, profile, search)
    except (OSError, UnicodeError, csv.Error):
        parser.error("Cannot read labels CSV.")
    except ValueError as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
