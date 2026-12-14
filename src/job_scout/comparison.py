"""Offline technical and suitability diagnostics on the same test split."""

import argparse
import csv
from collections import Counter
from dataclasses import replace
from pathlib import Path

from job_scout.evaluation import load_cases, metrics, report
from job_scout.filtering import evaluate
from job_scout.preferences import load_search
from job_scout.priority import Policy, load_policy, prioritize
from job_scout.profile import load_profile
from job_scout.technical import technical
from job_scout.views import Opportunity, select


def compare(
    labels: Path, profile_path: Path, search_path: Path, policy: Policy
) -> None:
    profile = load_profile(profile_path)
    search = profile.search(load_search(search_path))
    cases = [c for c in load_cases(labels) if c.split == "test"]
    if len(cases) < 10:
        raise ValueError("Need at least ten test rows.")
    print(f"{cases[0].origin} test sample only")
    report(cases, profile, search)
    with labels.open(encoding="utf-8-sig", newline="") as f:
        data = {r["id"].strip(): r for r in csv.DictReader(f)}
    rows = []
    for case in cases:
        job = case.job
        decision = evaluate(job, search, borderline=True)
        fit = technical(job, profile, search)
        if fit.score is not None and fit.score < profile.minimum_score:
            decision = replace(
                decision,
                exclusions=(*decision.exclusions, "below minimum technical score"),
            )
        rows.append(
            Opportunity(
                job,
                decision,
                fit,
                prioritize(job, fit, profile, search.constraints, policy),
            )
        )
    ranked = select(rows, "technical", policy)
    shortlist = select(rows, "application", policy)
    grades = [int(data[r.job.job_id]["label"]) for r in ranked]
    precision, ndcg = metrics(grades)
    print(
        f"fit-v2 Precision@10={precision:.3f} nDCG@10={ndcg:.3f} unscored={sum(r.fit.score is None for r in ranked)}"
    )
    print(f"Application shortlist: {len(shortlist)} of {len(rows)}")
    for field in ("seniority_suitability", "geographic_suitability"):
        pairs: Counter[tuple[str, str]] = Counter()
        for row in rows:
            human = data[row.job.job_id].get(field, "") or "blank"
            prediction = (
                row.priority.level
                if field.startswith("seniority")
                else row.priority.geo
            )
            pairs[human, prediction.state] += 1
        print(field, "(human, predicted)", dict(pairs))
    priority_order = sorted(
        ranked,
        key=lambda r: -(r.priority.value if r.priority.value is not None else -1),
    )
    for field in ("seniority_suitability", "geographic_suitability"):
        for label, ordering in (("technical", ranked), ("priority", priority_order)):
            positions = {
                answer: [
                    index
                    for index, r in enumerate(ordering)
                    if data[r.job.job_id].get(field) == answer
                ]
                for answer in ("yes", "no")
            }
            comparisons = [x < y for x in positions["yes"] for y in positions["no"]]
            print(
                field, label, "yes above no", sum(comparisons), "of", len(comparisons)
            )
    for name, view in (("technical", ranked), ("application", shortlist)):
        print(name, "top ten")
        for row in view[:10]:
            record = data[row.job.job_id]
            print(
                record.get("number", row.job.job_id),
                record["label"],
                row.fit.score,
                row.priority.value,
                row.priority.geo.state,
                row.priority.level.state,
                row.priority.authorization.status,
            )
        for key in ("seniority_suitability", "geographic_suitability", "eligibility"):
            print(
                key,
                dict(
                    Counter(data[r.job.job_id].get(key) or "blank" for r in view[:10])
                ),
            )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("labels", "profile", "search"):
        parser.add_argument("--" + key, type=Path, required=True)
    parser.add_argument("--priority", type=Path)
    args = parser.parse_args()
    try:
        compare(
            args.labels,
            args.profile,
            args.search,
            load_policy(args.priority) if args.priority else Policy(),
        )
    except (OSError, ValueError, csv.Error) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
