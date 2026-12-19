"""Inventory-aligned shadow adjustments. Pure, offline, no production entry point."""

import re
from collections import defaultdict
from dataclasses import dataclass, replace
from typing import Literal

from job_scout.calibration.evidence import Competency, ExperimentalEvidence
from job_scout.calibration.requirements import (
    Capability,
    Group,
    Interpretation,
    interpret,
)
from job_scout.profile import Profile
from job_scout.ranking import Component, Fit
from job_scout.skills.inventory import LEVELS
from job_scout.technical import _combine

VERSION = "aligned-1"
State = Literal["satisfied", "insufficient", "unknown", "not_required", "unresolved"]


@dataclass(frozen=True)
class Comparison:
    term: Capability
    record: Competency | None
    state: State
    reason: str


@dataclass(frozen=True)
class Finding:
    group: Group
    comparisons: tuple[Comparison, ...]
    state: State
    reason: str


@dataclass(frozen=True)
class Trial:
    source: str
    findings: tuple[Finding, ...]
    score: float | None
    edits: tuple[str, ...]
    version: str = VERSION


def compare(term: Capability, inventory: ExperimentalEvidence) -> Comparison:
    ref = inventory.lookup(term.canonical_id) if term.canonical_id else None
    record = ref.evidence if ref else None
    if not record:
        return Comparison(
            term, None, "unresolved", ref.status if ref else "unmapped capability"
        )
    if term.dimension == "ambiguous":
        return Comparison(term, record, "unresolved", "ambiguous dimension")
    levels = {"practical": record.practical, "theoretical": record.theoretical}
    values = [d for key, d in levels.items() if term.dimension in (key, "unspecified")]
    if any(not d.confirmed or d.level == "unknown" for d in values):
        return Comparison(term, record, "unknown", "incomplete candidate evidence")
    if not term.threshold:
        absent = all(d.level == "none" for d in values)
        return Comparison(
            term,
            record,
            "insufficient" if absent else "unknown",
            "confirmed absence"
            if absent
            else "rating available, threshold unspecified",
        )
    if term.threshold not in LEVELS[2:]:
        return Comparison(term, record, "unresolved", "unsupported threshold")
    passes = {LEVELS.index(d.level) >= LEVELS.index(term.threshold) for d in values}
    if len(passes) > 1:
        return Comparison(term, record, "unresolved", "judgment depends on dimension")
    return Comparison(
        term,
        record,
        "satisfied" if True in passes else "insufficient",
        f"{term.dimension} vs {term.threshold}"
        + (" (both agree)" if len(values) == 2 else ""),
    )


def match(group: Group, inventory: ExperimentalEvidence) -> Finding:
    if group.negated or group.importance == "not_required" or group.example:
        return Finding(
            group,
            tuple(
                Comparison(m, None, "not_required", "example or negation")
                for m in group.members
            ),
            "not_required",
            "example or negation",
        )
    checks = tuple(compare(m, inventory) for m in group.members)
    n = group.minimum
    if group.operator == "unresolved" or n is None or not 1 <= n <= len(checks):
        return Finding(group, checks, "unresolved", "indeterminate list")
    # A repeated synonym cannot satisfy two distinct pathways.
    by_id: dict[str, list[State]] = defaultdict(list)
    for c in checks:
        by_id[c.term.canonical_id or c.term.name].append(c.state)
    if len(by_id) < len(checks):
        return Finding(group, checks, "unresolved", "duplicate pathway")
    passed = sum(c.state == "satisfied" for c in checks)
    possible = len(checks) - sum(c.state == "insufficient" for c in checks)
    state: State
    if passed >= n:
        state = "satisfied"
    elif possible < n:
        state = "insufficient"
    elif any(c.state == "unresolved" for c in checks):
        state = "unresolved"
    else:
        state = "unknown"
    return Finding(
        group, checks, state, f"{passed} verified, {possible} possible, minimum {n}"
    )


def requirements(body: str, source: str) -> Interpretation:
    """Narrow scope repairs for flattened headings, retaining original offsets."""
    parsed = interpret(body, source=source)
    groups = []
    for g in parsed.groups:
        header = g.section.text if g.section else ""
        # Course names and adjacent flattened bullets are not reliable thresholds.
        prefix = g.clause.text[: g.members[0].mention.start - g.clause.start]
        if re.search(r"\bcoursework\s*:", prefix, re.IGNORECASE):
            g = replace(
                g,
                importance="uncertain",
                members=tuple(replace(m, threshold=None) for m in g.members),
                uncertainty=g.uncertainty + ("coursework title",),
            )
        if re.search(
            r"not required\s+(?:Intermediate|Advanced|Working|Basic) proficiency",
            prefix,
        ):
            g = replace(
                g,
                importance="uncertain",
                negated=False,
                cue=None,
                uncertainty=g.uncertainty + ("adjacent qualification",),
            )
        terms = []
        for m in g.members:
            if m.threshold and re.match(
                r"\s+" + re.escape(m.threshold) + r"\s+[A-Z]",
                body[m.mention.end :],
                re.IGNORECASE,
            ):
                m = replace(m, threshold=None)
                g = replace(
                    g, uncertainty=g.uncertainty + ("possible following bullet",)
                )
            terms.append(m)
        g = replace(g, members=tuple(terms))
        # An explicit expert qualification under Qualifications before the
        # preferred section. This is a scope hypothesis, not an inferred level.
        if (
            g.importance == "uncertain"
            and not g.example
            and header.lower() == "qualifications"
            and re.match(
                r"\s*Expert knowledge of at least one\b", g.clause.text, re.IGNORECASE
            )
        ):
            g = replace(
                g,
                importance="mandatory",
                uncertainty=tuple(
                    x
                    for x in g.uncertainty
                    if x
                    not in (
                        "importance unresolved",
                        "threshold unspecified for one or more terms",
                    )
                )
                + ("qualification heading interpretation",),
                members=tuple(
                    replace(m, threshold="expert") if m.threshold is None else m
                    for m in g.members
                ),
            )
        if (
            header.lower() == "preferred experience"
            and g.section
            and body[: g.section.start].endswith(" is ")
            and re.match(r"\s*with [^.]*? is necessary\b", g.clause.text)
            and not g.negated
            and not g.example
        ):
            g = replace(
                g,
                importance="mandatory",
                members=tuple(
                    replace(m, dimension="practical")
                    if m.dimension == "unspecified"
                    else m
                    for m in g.members
                ),
                uncertainty=g.uncertainty + ("flattened experience clause",),
            )
        groups.append(g)
    return replace(parsed, groups=tuple(groups))


def _supported(c: Comparison) -> bool:
    if not c.record or c.term.threshold or c.term.dimension == "ambiguous":
        return False
    return all(
        d.confirmed and d.level in LEVELS[2:]
        for name, d in (
            ("practical", c.record.practical),
            ("theoretical", c.record.theoretical),
        )
        if c.term.dimension in ("unspecified", name)
    )


def adjust(
    fit: Fit, findings: tuple[Finding, ...], profile: Profile
) -> tuple[float | None, tuple[str, ...]]:
    """Change only existing hits/misses backed by direct, scoped comparisons."""
    if fit.version != "fit-v3" or fit.score is None:
        return None, ()
    index: dict[str, list[tuple[Finding, Comparison]]] = defaultdict(list)
    for f in findings:
        for c in f.comparisons:
            if c.term.canonical_id:
                index[c.term.canonical_id].append((f, c))
    parts = fit.components.copy()
    edits = []
    for part in ("skills", "experience"):
        original = parts[part]
        hits = list(original.matches)
        gaps = list(original.gaps)
        changes = []
        for label in original.matches + original.gaps:
            name = label.split(" (")[0]
            entries = index.get(name, [])
            if not entries or "(transferable)" in label:
                continue
            mandatory = [
                (f, c)
                for f, c in entries
                if f.group.importance == "mandatory" and not f.group.example
            ]
            if label in hits:
                if any(
                    f.state == "insufficient"
                    and c.state == "insufficient"
                    and f.group.operator == "AND"
                    for f, c in mandatory
                ):
                    hits.remove(label)
                    gaps.append(name + " (required)")
                    changes.append(f"{name}: confirmed shortfall")
                continue
            reason = ""
            if not mandatory and any(f.group.negated for f, c in entries):
                reason = "negated"
            elif all(f.state == "satisfied" for f, c in entries):
                reason = "covered group"
            elif "not listed in profile" in label and all(
                _supported(c)
                and not f.group.example
                and f.group.importance in ("mandatory", "preferred")
                and f.group.operator == "AND"
                for f, c in entries
            ):
                reason = "documented, level unspecified"
            if reason:
                gaps.remove(label)
                changes.append(f"{name}: waive gap ({reason})")
        if changes and (hits or gaps):
            parts[part] = Component(tuple(hits), tuple(gaps), original.unknown)
            edits.extend(changes)
    if not edits:
        return fit.score, ()
    baseline = _combine(fit.components, profile)
    revised = _combine(parts, profile)
    factor = (
        0.6
        if any(s.startswith("critical:") for s in parts["experience"].unknown)
        else 1.0
    )
    if set(baseline.contributions) != set(fit.contributions) or any(
        abs(v * factor - fit.contributions[k]) > 1e-6
        for k, v in baseline.contributions.items()
    ):
        raise ValueError("Stored fit cannot be reconstructed with these weights")
    return round(sum(revised.contributions.values()) * factor, 2), tuple(edits)


def trial(
    body: str, source: str, fit: Fit, inventory: ExperimentalEvidence, profile: Profile
) -> Trial:
    parsed = requirements(body, source)
    findings = tuple(match(g, inventory) for g in parsed.groups)
    score, edits = adjust(fit, findings, profile)
    return Trial(source, findings, score, edits)
