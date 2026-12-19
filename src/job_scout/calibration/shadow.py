"""Read-only paired evaluation. Outputs to stdout only."""

import argparse
import csv
import json
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from pathlib import Path

from job_scout import portfolio, storage
from job_scout.calibration import dataset
from job_scout.calibration.aligned import VERSION, trial
from job_scout.calibration.evidence import load_evidence
from job_scout.discovery import AREAS
from job_scout.models import JobPosting
from job_scout.priority import Policy, local_policy
from job_scout.profile import load_profile
from job_scout.ranking import Component, Fit
from job_scout.skills import inventory


@dataclass(frozen=True)
class Judgment:
    source: str
    grade: int


@dataclass(frozen=True)
class Row:
    context: portfolio.Context
    before: float | None
    after: float | None
    coverage: float
    hits: int
    external: str
    edits: tuple[str, ...]


def reviews(jobs: dict[int, JobPosting]) -> dict[int, list[Judgment]]:
    out: dict[int, list[Judgment]] = defaultdict(list)
    ids: dict[str, list[int]] = defaultdict(list)
    urls: dict[str, list[int]] = defaultdict(list)
    for k, j in jobs.items():
        ids[f"{j.source}:{j.board_id}:{j.job_id}"].append(k)
        urls[j.url].append(k)
    with Path("private/human-v1/relevance_labels.csv").open(newline="") as f:
        for r in csv.DictReader(f):
            candidates = ids[r["id"]]
            if len(candidates) == 1 and r["origin"] == "human":
                out[candidates[0]].append(Judgment(r["number"], int(r["label"])))
    for label in dataset.read(dataset.ROOT / "labels.csv"):
        if label.job_id in jobs:
            j = jobs[label.job_id]
            if (j.title, j.company) != (label.title, label.employer):
                raise ValueError("Review identity changed")
            out[label.job_id].append(
                Judgment(f"top{label.review_rank}", label.user_rating)
            )
    with Path("private/h1/2026-12-14/preference-filtered/historical-human.csv").open(
        newline=""
    ) as f:
        for r in csv.DictReader(f):
            candidates = urls[r["url"]]
            if (
                len(candidates) == 1
                and r["technical_evidence_grade"]
                and r["source"] == "historical human review"
            ):
                k = candidates[0]
                if jobs[k].title != r["title"]:
                    raise ValueError("Pilot identity changed")
                out[k].append(
                    Judgment(r["pilot_id"], int(r["technical_evidence_grade"]))
                )
    return out


def tier(score: float | None, p: Policy) -> str:
    if score is None:
        return "unscored"
    if score >= p.strong_score:
        return "strong"
    return "relevant" if score >= p.relevant_score else "lower"


def ranks(rows: dict[int, Row], after: bool) -> dict[int, int]:
    def key(k: int) -> tuple[float, float, int, str, int]:
        r = rows[k]
        score = r.after if after else r.before
        return (
            -(score if score is not None else -1),
            -r.coverage,
            -r.hits,
            r.external,
            k,
        )

    return {
        k: i
        for i, k in enumerate(sorted(rows, key=key), 1)
        if rows[k].before is not None
    }


def summarize(
    rows: dict[int, Row], labels: dict[int, list[Judgment]], p: Policy
) -> None:
    old, new = ranks(rows, False), ranks(rows, True)
    print(
        "Policy",
        p.relevant_score,
        p.strong_score,
        "active",
        len(rows),
        "paired",
        len(old),
    )
    print(
        "Tiers", Counter((tier(r.before, p), tier(r.after, p)) for r in rows.values())
    )
    print(
        "Rank moves",
        sum(old[k] != new[k] for k in old),
        "top 20 retained",
        sum(old[k] <= 20 and new[k] <= 20 for k in old),
    )
    print("Area | total | paired | up | down | Strong before / after")
    for area in ("all", *AREAS, "untagged"):
        group = [
            r
            for r in rows.values()
            if area == "all" or area in (r.context.categories or ["untagged"])
        ]
        pairs = [
            (r.before, r.after)
            for r in group
            if r.before is not None and r.after is not None
        ]
        print(
            area,
            len(group),
            len(pairs),
            sum(a < b for a, b in pairs),
            sum(a > b for a, b in pairs),
            sum(a >= p.strong_score for a, b in pairs),
            sum(b >= p.strong_score for a, b in pairs),
        )
    print("Reviewed", len(labels), "judgments", sum(map(len, labels.values())))
    for k, obs in labels.items():
        if len(obs) > 1:
            print("Repeated", k, obs)
    for relevant in (True, False):
        cohort = [
            k
            for k, obs in labels.items()
            if any((o.grade >= 2) == relevant for o in obs)
        ]
        for after in (False, True):
            totals: Counter[str] = Counter()
            for k in cohort:
                row = rows[k]
                band = tier(row.after if after else row.before, p)
                totals[band] += 1
                totals["priority-like"] += band == "strong" and row.coverage >= 0.65
                totals["stored priority"] += row.context.queue == "priority"
            print(
                "Unique any grade",
                "2-3" if relevant else "0-1",
                "trial" if after else "stored",
                len(cohort),
                totals,
            )
    for grade in range(4):
        ids = [k for k, obs in labels.items() if any(o.grade == grade for o in obs)]
        print(
            "Unique jobs with grade",
            grade,
            len(ids),
            "lower score",
            [
                k
                for k in ids
                if rows[k].edits and (rows[k].before or 0) > (rows[k].after or 0)
            ],
            "rank drops",
            [(k, old[k], new[k]) for k in ids if k in old and old[k] < new[k]],
        )
        sample = [rows[k] for k, obs in labels.items() for o in obs if o.grade == grade]
        print("Grade", grade, len(sample))
        for after in [False, True]:
            counts: Counter[str] = Counter()
            for r in sample:
                s = r.after if after else r.before
                counts[tier(s, p)] += 1
                if tier(s, p) == "strong" and r.coverage >= 0.65:
                    counts["priority-like"] += 1
                if r.context.queue == "priority":
                    counts["stored priority"] += 1
            print("trial" if after else "stored", counts)
    print("ID | before after | rank before after | coverage | edits | judgments")
    for k, r in rows.items():
        if r.edits or k in (
            674,
            4363,
            2087,
            1156,
            2114,
            1192,
            1300,
            2020,
            1092,
            1524,
            2156,
            782,
        ):
            print(
                k,
                r.before,
                r.after,
                old.get(k),
                new.get(k),
                r.coverage,
                r.edits,
                labels.get(k, []),
            )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--explain", type=int)
    args = parser.parse_args()
    path = Path("private/profile.toml")
    profile = load_profile(path)
    policy = local_policy(None, path)
    snapshot = load_evidence()
    rows: dict[int, Row] = {}
    counts: Counter[str] = Counter()
    with inventory.connection() as db:
        contexts, _ = portfolio.select(db, portfolio.Filters(), policy)
        if args.explain is not None and args.explain not in contexts:
            parser.error("Unknown active ID")
        jobs = {}
        for k, ctx in contexts.items():
            if args.explain is not None and k != args.explain:
                continue
            posting, saved = db.execute(
                "select posting,assessment from jobs where id=?", (k,)
            ).fetchone()
            job = jobs[k] = storage.restore(posting)
            f = json.loads(saved)["fit"]
            f["components"] = {n: Component(**v) for n, v in f["components"].items()}
            fit = Fit(**f)
            t = trial(job.description or "", str(k), fit, snapshot, profile)
            if args.explain is not None:
                print(
                    json.dumps({"baseline": fit.score, "shadow": asdict(t)}, indent=2)
                )
                return
            rows[k] = Row(
                ctx,
                ctx.score,
                t.score,
                fit.coverage,
                sum(len(c.matches) for c in fit.components.values()),
                job.job_id,
                t.edits,
            )
            if fit.score is None:
                counts[
                    "unscored "
                    + fit.version
                    + (
                        " no contributions"
                        if not fit.contributions
                        else " with contributions"
                    )
                ] += 1
            counts["description"] += bool(job.description)
            counts["with groups"] += bool(t.findings)
            counts["with decisive group"] += any(
                g.state in ("satisfied", "insufficient") for g in t.findings
            )
            counts["high component coverage"] += fit.coverage >= 0.65
            for g in t.findings:
                counts[g.state] += 1
                counts["mandatory " + g.state] += g.group.importance == "mandatory"
                counts["example"] += g.group.example
                counts["negated"] += g.group.negated
                counts["terms"] += len(g.comparisons)
                counts["mandatory unknown or unresolved"] += (
                    g.group.importance == "mandatory"
                    and g.state in ("unknown", "unresolved")
                )
                counts["mandatory"] += g.group.importance == "mandatory"
                counts["explicit levels"] += sum(
                    c.term.threshold is not None for c in g.comparisons
                )
    print(VERSION, counts)
    print("Weights", profile.weights, "taxonomy", snapshot.taxonomy_version)
    print(
        "Priority-like = Strong with stored coverage >= 0.65. Stored priority is unchanged. Mixed judgments count in both unique cohorts."
    )
    print(
        "Nonrandom historical diagnostics only. Rank ties use stored coverage, hit count, external ID and local ID."
    )
    summarize(rows, reviews(jobs), policy)


if __name__ == "__main__":
    main()
