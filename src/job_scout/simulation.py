"""Read-only replay of fixed VI-C.1 observations under local rating changes."""

import argparse
import json
import sqlite3
import sys
from collections.abc import Sequence
from dataclasses import asdict, dataclass, replace

from . import accessibility as a
from .skills import inventory, taxonomy

Spec = tuple[str, str, str]
DIMENSIONS = ("practical", "theoretical")


@dataclass(frozen=True)
class Change:
    skill: str
    dimension: str
    original: str
    hypothetical: str
    improvement: bool | None


@dataclass(frozen=True)
class Transition:
    requirement_id: str
    requirement: a.Requirement
    threshold_source: str
    effective_threshold: str | None
    hypothetical_level: str | None
    before: str
    after: str
    explanation: str


@dataclass(frozen=True)
class Comparison:
    mode: str
    baseline: list[str]
    hypothetical: list[str]
    classification_changed: bool
    assessed_before: int
    assessed_after: int
    total: int
    newly_satisfied: dict[str, int]
    remaining_required_gaps: list[str]
    remaining_unassessed: list[str]
    transitions: list[Transition]


@dataclass(frozen=True)
class Scenario:
    job_id: int
    employer: str
    title: str
    description_quality: str
    changes: list[Change]
    constraints: list[a.Constraint]
    assumptions: list[Spec]
    evidence_only: Comparison
    exploratory: Comparison | None


def validate(
    specs: Sequence[Spec], *, assumptions: bool = False
) -> dict[tuple[str, str], str]:
    result: dict[tuple[str, str], str] = {}
    for name, dim, target in specs:
        if assumptions and name not in ("required", "preferred", "unspecified"):
            raise ValueError("Assumption needs required, preferred or unspecified")
        if (
            dim not in DIMENSIONS
            or target not in inventory.LEVELS[2 if assumptions else 1 :]
        ):
            raise ValueError(f"Invalid dimension or level for {name}")
        if (name, dim) in result:
            raise ValueError(f"Duplicate specification for {name} {dim}")
        result[name, dim] = target
    return result


def compare(
    base: a.Analysis,
    targets: dict[tuple[str, str], str],
    rules: dict[tuple[str, str], str],
) -> Comparison:
    before = []
    after = []
    rows = []
    counts = dict.fromkeys(("required", "preferred", "unspecified"), 0)
    missing = []
    gaps = []
    for i, r in enumerate(base.requirements, 1):
        rid = f"{base.job_id}/R{i}"
        level = r.threshold
        source = "explicit" if level else "unknown"
        old = new = r
        if r.skill and r.dimension and r.confirmed is not None:
            if not level and (r.importance, r.dimension) in rules:
                level = rules[r.importance, r.dimension]
                source = "assumed"
            target = targets.get((r.skill, r.dimension), r.confirmed)
            old = replace(r, status=a.compare_level(r.confirmed, level)[0])
            new = replace(r, status=a.compare_level(target, level)[0], confirmed=target)
        before.append(old)
        after.append(new)
        if old.status == "gap" and new.status == "satisfied":
            counts[r.importance] += 1
        if new.status == "gap" and r.importance == "required":
            gaps.append(rid)
        if new.status not in ("gap", "satisfied"):
            missing.append(rid)
        if new.status in ("gap", "satisfied"):
            reason = f"{new.confirmed} {'meets' if new.status == 'satisfied' else 'falls below'} {source} {level}"
            if old.status == "unknown":
                reason += " (unknown baseline, improvement unverified)"
        elif new.status == "ambiguous" and r.dimension:
            reason = "No threshold available"
        else:
            reason = r.reason
        rows.append(
            Transition(
                rid, r, source, level, new.confirmed, old.status, new.status, reason
            )
        )

    def summary(items: list[a.Requirement]) -> a.Analysis:
        return a.summarize(
            base.job_id,
            base.employer,
            base.title,
            base.description_quality,
            items,
            base.constraints,
        )

    left, right = summary(before), summary(after)
    return Comparison(
        "exploratory" if rules else "evidence-only",
        left.findings,
        right.findings,
        left.findings != right.findings,
        left.assessed,
        right.assessed,
        base.total,
        counts,
        gaps,
        missing,
        rows,
    )


def simulate(
    db: sqlite3.Connection,
    job_id: int,
    changes: Sequence[Spec],
    assumptions: Sequence[Spec] = (),
) -> Scenario:
    if not changes:
        raise ValueError("Provide at least one change")
    base = a.analyze(db, job_id)
    known = a.ratings(db)
    targets = validate(changes)
    rules = validate(assumptions, assumptions=True)
    edits = []
    for (skill, dim), target in targets.items():
        if skill not in known or skill in taxonomy.UNCLEAR:
            raise ValueError(
                f"Unknown, ambiguous or archived ID: {skill}. Use a canonical inventory ID."
            )
        rating = known[skill]
        current = rating.practical if dim == "practical" else rating.theoretical
        if inventory.LEVELS.index(target) < inventory.LEVELS.index(current):
            raise ValueError(f"Downgrade rejected for {skill} {dim}")
        edits.append(
            Change(
                skill,
                dim,
                current,
                target,
                None if current == "unknown" else target != current,
            )
        )
    return Scenario(
        job_id,
        base.employer,
        base.title,
        base.description_quality,
        edits,
        base.constraints,
        [(name, dim, value) for (name, dim), value in rules.items()],
        compare(base, targets, {}),
        compare(base, targets, rules) if rules else None,
    )


def render(result: Scenario) -> str:
    lines = [
        f"#{result.job_id} {result.employer} — {result.title} · description {result.description_quality}"
    ]
    for c in result.changes:
        label = (
            "unknown baseline"
            if c.improvement is None
            else "improvement"
            if c.improvement
            else "unchanged"
        )
        lines.append(
            f"{c.skill} {c.dimension} {c.original} → {c.hypothetical} ({label})"
        )
    if not result.evidence_only.total:
        lines.append("No required or unspecified comparisons available.")
    for report in (result.evidence_only, result.exploratory):
        if not report:
            continue
        lines.append(
            f"\n{report.mode.upper()} · {' | '.join(report.baseline)} → {' | '.join(report.hypothetical)}"
        )
        if report.mode == "exploratory":
            lines.extend("Assume " + " ".join(rule) for rule in result.assumptions)
        lines.append(
            f"Core comparisons {report.assessed_before}/{report.total} → {report.assessed_after}/{report.total}"
        )
        lines.append(
            (
                "Newly satisfied from known gaps · "
                if report.mode == "evidence-only"
                else "Newly satisfied under assumptions · "
            )
            + " · ".join(f"{k} {v}" for k, v in report.newly_satisfied.items())
        )
        for t in report.transitions:
            r = t.requirement
            threshold = (
                f"{t.threshold_source} {t.effective_threshold}"
                if t.effective_threshold
                else "unknown"
            )
            lines.append(
                f"{t.requirement_id} {r.importance} {r.skill or r.evidence.term} [{r.dimension or 'dimension unclear'}, threshold {threshold}] {r.confirmed or '?'} → {t.hypothetical_level or '?'} · {t.before} → {t.after} · {t.explanation}\n  {r.evidence.excerpt}"
            )
        lines.append(
            "Remaining mandatory gaps · "
            + (", ".join(report.remaining_required_gaps) or "none identified")
        )
        lines.append(
            "Unassessed · "
            + (", ".join(report.remaining_unassessed) or "none identified")
        )
    lines.append("\nFixed non-skill evidence · full eligibility unverified")
    lines.extend(f"{c.rule} [{c.status}] {c.evidence}" for c in result.constraints)
    return "\n".join(lines)


def main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(prog="job_scout accessibility simulate")
    parser.add_argument("--job-id", required=True, type=int)
    parser.add_argument(
        "--change",
        action="append",
        nargs=3,
        metavar=("SKILL", "DIMENSION", "LEVEL"),
        required=True,
        help="Repeat for additional canonical skill IDs",
    )
    parser.add_argument(
        "--assume",
        action="append",
        nargs=3,
        metavar=("IMPORTANCE", "DIMENSION", "LEVEL"),
        default=[],
        help="Add an exploratory comparison for missing thresholds only",
    )
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        with inventory.connection() as db:
            result = simulate(db, args.job_id, args.change, args.assume)
        print(json.dumps(asdict(result), indent=2) if args.json else render(result))
        return 0
    except (ValueError, sqlite3.Error, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
