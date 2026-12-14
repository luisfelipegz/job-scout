"""Replay fit-v3 against already inspected human or AI reference data."""

import argparse
import csv
from collections import Counter
from dataclasses import replace
from pathlib import Path

from job_scout.classification import classify
from job_scout.evaluation import baseline, metrics
from job_scout.filtering import evaluate
from job_scout.models import JobPosting
from job_scout.preferences import load_search
from job_scout.priority import Policy, load_policy, prioritize
from job_scout.profile import load_profile
from job_scout.ranking import order, score
from job_scout.refinement import refine, refined_fit
from job_scout.technical import technical
from job_scout.views import Opportunity, select


def read(path: Path) -> dict[str, dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f, strict=True))
    data = {r["id"]: r for r in rows}
    if len(rows) != len(data) or not all(data):
        raise ValueError("Duplicate or missing posting IDs")
    return data


def measure(counts: Counter[str], positive: int) -> str:
    tp = counts["yes"]
    decided = tp + counts["no"]
    precision = f"{tp / decided:.1%}" if decided else "N/A"
    recall = f"{tp / positive:.1%}" if positive else "N/A"
    return f"precision {precision}, recall {recall}"


def diagnose(
    sample: Path, labels: Path, profile_path: Path, search_path: Path, policy: Policy
) -> None:
    pool = read(sample)
    data = read(labels)
    if pool.keys() != data.keys() or len({r["origin"] for r in data.values()}) != 1:
        raise ValueError("Sample identity or provenance mismatch")
    profile = load_profile(profile_path)
    search = profile.search(load_search(search_path))
    jobs = []
    previous = []
    current = []
    for key, x in pool.items():
        reference = data[key]
        if (
            reference["number"] != x["number"]
            or reference["origin"] != x["origin"]
            or reference["label"] not in ("0", "1", "2", "3")
        ):
            raise ValueError("Invalid identity, origin or grade")
        if x["split"] != "test":
            continue
        job = JobPosting(
            "evaluation",
            "offline",
            key,
            x["company"],
            x["title"].strip(),
            x["url"],
            location=x["location"] or None,
            workplace_type=x["workplace_type"] or None,
            description=x["description"].strip(),
        )
        jobs.append(job)
        decision = evaluate(job, search, borderline=True)
        for fit in (technical(job, profile, search), refined_fit(job, profile, search)):
            filtered = decision
            if fit.score is not None and fit.score < profile.minimum_score:
                filtered = replace(
                    decision,
                    exclusions=(*decision.exclusions, "below minimum technical score"),
                )
            if fit.version == "fit-v2":
                previous.append(
                    Opportunity(
                        job,
                        filtered,
                        fit,
                        prioritize(job, fit, profile, search.constraints, policy),
                    )
                )
            else:
                current.append(refine(job, filtered, fit, profile, search, policy))
    print("Diagnostic only", next(iter(data.values()))["origin"], len(jobs))
    for name, ranking in (
        ("skills", sorted(jobs, key=lambda j: (-baseline(j, profile), j.job_id))),
        (
            "fit-v1",
            sorted(
                jobs, key=lambda j: order(j, score(j, classify(j, search), profile))
            ),
        ),
        ("fit-v2", [r.job for r in select(previous, "technical", policy)]),
        ("fit-v3", [r.job for r in select(current, "technical", policy)]),
    ):
        grades = [int(data[j.job_id]["label"]) for j in ranking]
        precision, ndcg = metrics(grades)
        print(
            name,
            f"P@10 {precision:.3f} nDCG@10 {ndcg:.3f}",
            [data[j.job_id]["number"] for j in ranking[:10]],
        )
    priority = select(current, "priority", policy)
    review = select(current, "review", policy)
    positive = sum(data[j.job_id].get("application_suitability") == "yes" for j in jobs)
    for name, group in (
        ("v2", select(previous, "application", policy)),
        ("priority", priority),
        ("review", review),
        ("combined", priority + review),
    ):
        labels_group = [data[r.job.job_id] for r in group]
        counts = Counter(
            x.get("application_suitability") or "missing" for x in labels_group
        )
        print(
            name,
            len(group),
            dict(counts),
            measure(counts, positive),
            "technical >=2",
            sum(int(x["label"]) >= 2 for x in labels_group),
        )
    print(
        "career stages",
        Counter(r.priority.level.state for r in previous),
        Counter(r.priority.level.state for r in current),
    )
    print(
        "Authorization (reference, assessed)",
        Counter(
            (
                data[r.job.job_id].get("eligibility") or "missing",
                str(r.priority.authorization.status),
            )
            for r in current
        ),
    )
    print(
        "ID queue technical-grade application-reference seniority-reference seniority fit priority geography authorization title | career evidence | queue reason"
    )
    for row in sorted(current, key=lambda r: -(r.priority.value or 0)):
        label = data[row.job.job_id]
        print(
            label["number"],
            row.queue,
            label["label"],
            label.get("application_suitability", "-"),
            label.get("seniority_suitability") or "-",
            row.priority.level.state,
            row.fit.score,
            row.priority.value,
            row.priority.geo.state,
            row.priority.authorization.status,
            row.job.title,
            "|",
            row.priority.level.reason,
            "|",
            row.reason,
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("sample", "labels", "profile", "search"):
        parser.add_argument("--" + key, type=Path, required=True)
    parser.add_argument("--priority", type=Path)
    args = parser.parse_args()
    diagnose(
        args.sample,
        args.labels,
        args.profile,
        args.search,
        load_policy(args.priority) if args.priority else Policy(),
    )


if __name__ == "__main__":
    main()
