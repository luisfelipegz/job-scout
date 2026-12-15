"""Experimental portfolio summaries from fixed accessibility observations."""

import argparse
import json
import sqlite3
import sys
from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from . import accessibility as a
from . import registry, storage
from . import simulation as sim
from .discovery import AREAS
from .eligibility import Assessment, Check, Status
from .priority import Policy, local_policy
from .skills import inventory, taxonomy
from .skills.market import representative

Json = dict[str, Any]
LEVELS = inventory.LEVELS
IMPORTANCE = ("required", "preferred", "unspecified")
MODES = ("basic", "working", "advanced")


@dataclass(frozen=True)
class Filters:
    category: str | None = None
    employer: str | None = None
    tier: str | None = None
    eligibility: str | None = None
    status: str = "active"
    queue: str | None = None


@dataclass(frozen=True)
class Context:
    employer: str
    categories: list[str]
    score: float | None
    tier: str
    eligibility: str
    queue: str
    content_hash: str


def select(
    db: sqlite3.Connection, f: Filters, policy: Policy
) -> tuple[dict[int, Context], dict[str, list[int]]]:
    groups, _ = registry.link(db, persist=False)
    tags: dict[int, set[str]] = defaultdict(set)
    for k, tag in db.execute("SELECT job,category FROM discovery"):
        tags[k].add(tag)
    excluded: dict[str, list[int]] = defaultdict(list)
    candidates: dict[int, list[sqlite3.Row]] = defaultdict(list)
    for row in db.execute("""SELECT j.*, e.official_name,s.status,s.access FROM jobs j
        LEFT JOIN sources s USING(source,board) LEFT JOIN employers e ON s.employer=e.id ORDER BY j.id"""):
        k = row["id"]
        if row["status"] != "active" or row["access"] != "public":
            excluded["source unavailable"].append(k)
        elif f.status != "all" and (row["misses"] == 0) != (f.status == "active"):
            excluded["posting status"].append(k)
        else:
            candidates[groups[k]].append(row)
    selected = {}
    for rows in candidates.values():
        pool = [r for r in rows if not r["misses"]] or rows
        k = representative({r["id"]: storage.restore(r["posting"]) for r in pool})
        row = next(r for r in rows if r["id"] == k)
        for r in rows:
            if r["id"] != k:
                excluded["duplicate"].append(r["id"])
        areas = sorted({tag for r in pool for tag in tags[r["id"]]})
        saved = json.loads(row["assessment"])
        fit = saved.get("fit", {})
        score = fit.get("score") if fit.get("version") == "fit-v3" else None
        tier = (
            "unscored"
            if score is None
            else "strong"
            if score >= policy.strong_score
            else "relevant"
            if score >= policy.relevant_score
            else "lower"
        )
        auth = saved.get("priority", {}).get(
            "authorization", saved.get("decision", {}).get("eligibility", {})
        )
        status = Assessment(
            tuple(Check(**c) for c in auth.get("checks", []))
        ).status.value
        name = row["official_name"]
        for reason, fail in (
            ("category", f.category and f.category not in areas),
            ("employer", f.employer and f.employer.casefold() != name.casefold()),
            ("tier", f.tier and tier != f.tier),
            ("eligibility", f.eligibility and status != f.eligibility),
            ("queue", f.queue and row["queue"] != f.queue),
        ):
            if fail:
                excluded[reason].append(k)
                break
        else:
            selected[k] = Context(
                name, areas, score, tier, status, row["queue"], row["content_hash"]
            )
    return dict(sorted(selected.items())), dict(excluded)


def changes(
    known: dict[str, a.Rating],
    skill: str | None = None,
    dimension: str | None = None,
    to: str | None = None,
    cap: str = "expert",
) -> list[sim.Change]:
    if skill and (skill not in known or skill in taxonomy.UNCLEAR):
        raise ValueError("Use an active canonical competency ID")
    if to and LEVELS.index(to) > LEVELS.index(cap):
        raise ValueError("Target exceeds cap")
    result = []
    for name in sorted(known):
        if (skill and name != skill) or name in taxonomy.UNCLEAR:
            continue
        for dim in sim.DIMENSIONS:
            if dimension and dim != dimension:
                continue
            current = getattr(known[name], dim)
            if current == "unknown" or LEVELS.index(current) >= LEVELS.index(to or cap):
                continue
            result.append(
                sim.Change(
                    name, dim, current, to or LEVELS[LEVELS.index(current) + 1], True
                )
            )
    if skill and not result:
        raise ValueError(
            "No upward change from a confirmed proficiency within the requested limits"
        )
    return result


def distribution(ids: list[int], contexts: dict[int, Context]) -> Json:
    return {
        "tiers": Counter(contexts[k].tier for k in ids),
        "categories": Counter(tag for k in ids for tag in contexts[k].categories),
        "eligibility": Counter(contexts[k].eligibility for k in ids),
        "queues": Counter(contexts[k].queue for k in ids),
    }


def coverage(
    jobs: dict[int, a.Analysis],
    known: dict[str, a.Rating],
    contexts: dict[int, Context],
) -> list[Json]:
    missing: dict[str, dict[str, set[int]]] = defaultdict(lambda: defaultdict(set))
    for k, job in jobs.items():
        for r in job.requirements:
            if not r.skill:
                continue
            for dim in [r.dimension] if r.dimension else sim.DIMENSIONS:
                if getattr(known.get(r.skill, a.Rating()), dim) == "unknown":
                    group = missing[r.skill]
                    group[r.importance].add(k)
                    group["jobs"].add(k)
                    if r.dimension:
                        group["dimension_identified"].add(k)
                        group[dim].add(k)
                    if r.threshold and r.dimension:
                        group["explicit_comparison_missing"].add(k)
                    if r.mapping.startswith("ML context"):
                        group["contextual_mapping"].add(k)
    result = []
    for skill, group in sorted(
        missing.items(), key=lambda x: (-len(x[1]["jobs"]), x[0])
    ):
        ids = sorted(group["jobs"])
        result.append(
            dict(
                skill=skill,
                postings=len(ids),
                job_ids=ids,
                relevant=sum(contexts[k].tier in ("strong", "relevant") for k in ids),
                **{
                    key: len(group[key])
                    for key in (
                        *IMPORTANCE,
                        *sim.DIMENSIONS,
                        "dimension_identified",
                        "explicit_comparison_missing",
                        "contextual_mapping",
                    )
                },
            )
        )
    return result


def baseline(jobs: dict[int, a.Analysis]) -> Json:
    counts: Counter[str] = Counter()
    for job in jobs.values():
        reqs = job.requirements
        counts["with_requirements"] += bool(reqs)
        counts["explicit_assessable"] += any(
            r.status in ("gap", "satisfied") for r in reqs
        )
        counts["assumption_ready"] += any(
            r.dimension and r.skill and not r.threshold and r.confirmed != "unknown"
            for r in reqs
        )
        counts["core_assessed"] += job.assessed
        counts["core_total"] += job.total
        for r in reqs:
            counts["satisfied"] += r.status == "satisfied"
            counts["unknown_rating"] += r.confirmed == "unknown"
            counts["ambiguous_mapping"] += r.skill is None
            counts["missing_threshold"] += not r.threshold
            counts["missing_dimension"] += not r.dimension
            counts["requirements"] += 1
    return {
        "counts": counts,
        "findings": Counter(f for j in jobs.values() for f in j.findings),
        "blocked_postings": sum(
            any(c.status == "barrier" for c in job.constraints) for job in jobs.values()
        ),
        "barriers": Counter(
            rule
            for j in jobs.values()
            for rule in {c.rule for c in j.constraints if c.status == "barrier"}
        ),
        "review": Counter(
            rule
            for j in jobs.values()
            for rule in {c.rule for c in j.constraints if c.status == "review"}
        ),
    }


def run(
    jobs: dict[int, a.Analysis],
    contexts: dict[int, Context],
    known: dict[str, a.Rating],
    scenarios: list[sim.Change],
    overrides: Sequence[sim.Spec] = (),
) -> Json:
    """Cache the unchanged population by mode. Replay only matching dimensions."""
    index: dict[tuple[str, str], list[int]] = defaultdict(list)
    for k, j in jobs.items():
        for r in j.requirements:
            if r.skill and r.dimension and r.confirmed != "unknown":
                bucket = index[r.skill, r.dimension]
                if not bucket or bucket[-1] != k:
                    bucket.append(k)
    custom = sim.validate(overrides, assumptions=True)
    modes: dict[str, dict[tuple[str, str], str]] = {"explicit": {}}
    for name in MODES:
        modes[name] = {
            (i, d): name for i in IMPORTANCE for d in sim.DIMENSIONS
        } | custom
    results: list[Json] = [{"change": asdict(c), "outcomes": {}} for c in scenarios]
    mode_stats: Json = {}
    for mode, rules in modes.items():
        gaps: Counter[str] = Counter()
        unresolved = 0
        for j in jobs.values():
            initial = sim.compare(j, {}, rules)
            gaps.update(
                t.requirement.importance
                for t in initial.transitions
                if t.before == "gap"
            )
            unresolved += "Insufficient information" in initial.baseline
        mode_stats[mode] = {
            "assumptions": [(*pair, v) for pair, v in rules.items()],
            "gaps": dict(gaps),
            "unresolved": unresolved,
        }
        for c, result in zip(scenarios, results, strict=True):
            target = (c.skill, c.dimension)
            affected: list[Json] = []
            improved: Counter[str] = Counter()
            assumed: Counter[str] = Counter()
            pending = unresolved
            for k in index[target]:
                diff = sim.compare(jobs[k], {target: c.hypothetical}, rules)
                closed = [
                    t
                    for t in diff.transitions
                    if t.before == "gap" and t.after == "satisfied"
                ]
                if not closed:
                    continue
                improved.update(t.requirement.importance for t in closed)
                assumed.update(
                    t.requirement.importance
                    for t in closed
                    if t.threshold_source == "assumed"
                )
                pending += int("Insufficient information" in diff.hypothetical) - int(
                    "Insufficient information" in diff.baseline
                )
                affected.append(
                    {
                        "job_id": k,
                        "closed": [
                            (
                                t.requirement_id,
                                t.threshold_source,
                                t.effective_threshold,
                            )
                            for t in closed
                        ],
                        "before": diff.baseline,
                        "after": diff.hypothetical,
                        "remaining_required": diff.remaining_required_gaps,
                        "unassessed": diff.remaining_unassessed,
                    }
                )
            ids = [x["job_id"] for x in affected]
            result["outcomes"][mode] = dict(
                newly_satisfied=dict(improved),
                assumed_only=dict(assumed),
                remaining={i: gaps[i] - improved[i] for i in IMPORTANCE},
                unresolved=pending,
                affected=affected,
                technical_readiness=len(ids),
                changed=sum(x["before"] != x["after"] for x in affected),
                accessible=sum(
                    "Accessible on assessed requirements" in x["after"]
                    and x["before"] != x["after"]
                    for x in affected
                ),
                blocked=sum(
                    "Non-skill barriers identified" in x["after"] for x in affected
                ),
                **distribution(ids, contexts),
            )
    for result in results:
        outcomes = result["outcomes"]
        sets = [
            {
                x["job_id"]
                for x in outcomes[m]["affected"]
                if any(src == "assumed" for _, src, _ in x["closed"])
            }
            for m in MODES
        ]
        result["explicit_support"] = bool(outcomes["explicit"]["affected"])
        result["sensitivity"] = (
            "unsupported"
            if not any(sets)
            else "consistent"
            if all(s == sets[0] for s in sets)
            else "sensitive"
        )
    return {
        "baseline": baseline(jobs),
        "modes": mode_stats,
        "scenarios": results,
        "coverage": coverage(jobs, known, contexts),
    }


def portfolio(
    db: sqlite3.Connection,
    f: Filters,
    *,
    skill: str | None = None,
    dimension: str | None = None,
    to: str | None = None,
    cap: str = "expert",
    overrides: Sequence[sim.Spec] = (),
) -> Json:
    latest = db.execute(
        "SELECT id,started,incomplete FROM runs WHERE mode='daily' ORDER BY id DESC LIMIT 1"
    ).fetchone()
    if not latest or latest["incomplete"]:
        raise ValueError("A completed latest daily scan is required")
    meta = db.execute("SELECT version FROM skill_meta").fetchone()
    if not meta or meta[0] != 2:
        raise ValueError("Granular inventory required")
    known = a.ratings(db)
    scenarios = changes(known, skill, dimension, to, cap)
    sim.validate(overrides, assumptions=True)
    policy = local_policy(None, Path("private/profile.toml"))
    contexts, excluded = select(db, f, policy)
    jobs = {k: a.analyze(db, k, known=known) for k in contexts}
    return dict(
        snapshot=dict(latest),
        request={"skill": skill, "dimension": dimension, "to": to, "cap": cap},
        filters=asdict(f),
        thresholds=[policy.relevant_score, policy.strong_score],
        selected=len(contexts),
        analyzed=len(jobs),
        excluded=excluded,
        distribution=distribution(list(contexts), contexts),
        contexts={k: asdict(v) for k, v in contexts.items()},
        jobs={k: asdict(v) for k, v in jobs.items()},
        **run(jobs, contexts, known, scenarios, overrides),
    )


def render(report: Json, top: int) -> str:
    lines = [
        f"Daily run {report['snapshot']['id']} · selected {report['selected']} · analyzed {report['analyzed']}",
        "Excluded " + str({k: len(v) for k, v in report["excluded"].items()}),
    ]
    for group in (report["distribution"], report["baseline"]):
        lines.extend(
            f"{k} {dict(v) if isinstance(v, dict) else v}" for k, v in group.items()
        )
    lines.append(
        "Explicit mandatory / preferred gaps "
        + str(report["modes"]["explicit"]["gaps"])
    )
    lines.append(
        f"{len(report['scenarios'])} independent scenarios. Assumed levels apply only to missing thresholds."
    )
    for m in MODES:
        rules = report["modes"][m]["assumptions"]
        custom = [f"{imp}/{dim}={level}" for imp, dim, level in rules if level != m]
        if custom:
            lines.append(f"{m} overrides " + ", ".join(custom))
    for key in ("explicit_support", "sensitivity"):
        explicit = key == "explicit_support"

        def count(r: Json, explicit: bool = explicit) -> int:
            return (
                int(r["outcomes"]["explicit"]["technical_readiness"])
                if explicit
                else max(sum(r["outcomes"][m]["assumed_only"].values()) for m in MODES)
            )

        lines.append(
            "Explicit improvements by distinct postings"
            if explicit
            else "Exploratory improvements by peak assumed requirements closed"
        )
        ranked = [r for r in report["scenarios"] if count(r)]
        if not ranked:
            lines.append("No observed improvements")
        for r in sorted(ranked, key=count, reverse=True)[:top]:
            c = r["change"]
            lines.append(
                f"{c['skill']} {c['dimension']} {c['original']} → {c['hypothetical']} · exploratory {r['sensitivity']}"
            )
            for mode in ["explicit"] if explicit else MODES:
                o = r["outcomes"][mode]
                lines.append(
                    f"  {mode} · closed {o['newly_satisfied']} (assumed subset {o['assumed_only']}) · {o['technical_readiness']} jobs · {o['changed']} changed · {o['accessible']} newly accessible on assessed requirements · {o['blocked']} blocked · remaining {o['remaining']} · unresolved {o['unresolved']} · fit {dict(o['tiers'])} · eligibility {dict(o['eligibility'])}"
                )
    lines.append("Assessment gaps by skill (includes ambiguous wording)")
    lines.extend(
        f"{r['skill']} · {r['postings']} postings · {r['relevant']} relevant or strong · {r['dimension_identified']} explicit dimension"
        for r in report["coverage"][:top]
    )
    return "\n".join(lines)


def main(argv: Sequence[str]) -> int:
    p = argparse.ArgumentParser(prog="job_scout accessibility opportunities")
    p.add_argument("--category", choices=AREAS)
    p.add_argument("--employer")
    p.add_argument("--tier", choices=["strong", "relevant", "lower", "unscored"])
    p.add_argument("--queue", choices=["audit", "priority", "review"])
    p.add_argument("--eligibility", choices=list(Status))
    p.add_argument("--status", choices=["active", "missed", "all"], default="active")
    p.add_argument("--skill")
    p.add_argument("--dimension", choices=sim.DIMENSIONS)
    p.add_argument("--to", choices=LEVELS[2:])
    p.add_argument("--cap", choices=LEVELS[2:], default="expert")
    p.add_argument(
        "--assume",
        action="append",
        nargs=3,
        default=[],
        metavar=("IMPORTANCE", "DIMENSION", "LEVEL"),
    )
    p.add_argument("--top", type=int, default=10)
    p.add_argument("--json", action="store_true")
    args = p.parse_args(argv)
    if args.top < 1:
        p.error("--top must be positive")
    try:
        with inventory.connection() as db:
            result = portfolio(
                db,
                Filters(
                    args.category,
                    args.employer,
                    args.tier,
                    args.eligibility,
                    args.status,
                    args.queue,
                ),
                skill=args.skill,
                dimension=args.dimension,
                to=args.to,
                cap=args.cap,
                overrides=args.assume,
            )
        print(
            json.dumps(result, sort_keys=True)
            if args.json
            else render(result, args.top)
        )
        return 0
    except (OSError, sqlite3.Error, ValueError) as e:
        print(str(e), file=sys.stderr)
        return 1
