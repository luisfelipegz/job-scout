"""Synthetic evidence only. Regression clauses use the experimental interface."""

from dataclasses import replace
from pathlib import Path
from typing import Literal

import pytest

from job_scout.calibration.aligned import adjust, compare, match, requirements
from job_scout.calibration.evidence import (
    Competency,
    Dimension,
    ExperimentalEvidence,
    Origin,
)
from job_scout.calibration.requirements import Capability, Span
from job_scout.profile import load_profile
from job_scout.ranking import Component
from job_scout.technical import _combine


def evidence() -> ExperimentalEvidence:
    def rating(level: str) -> Dimension:
        return Dimension(level, level != "unknown", Origin(1, "fixture", "manual"))

    levels = {
        "python": "advanced",
        "c++": "working",
        "java": "none",
        "cuda": "none",
        "gpu computing": "advanced",
        "sql": "basic",
        "excel": "working",
        "simulation": "expert",
        "machine learning": "expert",
        "instrumentation": "working",
        "metrology": "working",
        "jax": "unknown",
    }
    return ExperimentalEvidence(
        {
            n: Competency(n, rating(v), rating("advanced" if n == "cuda" else v))
            for n, v in levels.items()
        },
        "fixture",
        {},
        frozenset(),
        frozenset({"ambiguous"}),
    )


def term(name: str) -> Capability:
    return Capability(name, name, Span(0, len(name), name), "practical", "working")


@pytest.mark.parametrize(
    ("name", "state"),
    [
        ("sql", "insufficient"),
        ("jax", "unknown"),
        ("ambiguous", "unresolved"),
        ("molecular dynamics", "unresolved"),
        ("cuda", "insufficient"),
        ("c", "unresolved"),
        ("c++", "satisfied"),
    ],
)
def test_exact(name: str, state: str) -> None:
    assert compare(term(name), evidence()).state == state


def test_independent() -> None:
    t = term("cuda")
    assert (
        compare(replace(t, dimension="unspecified"), evidence()).state == "unresolved"
    )
    assert compare(replace(t, dimension="theoretical"), evidence()).state == "satisfied"
    assert (
        compare(replace(term("excel"), threshold=None), evidence()).state == "unknown"
    )
    assert compare(replace(t, threshold=None), evidence()).state == "insufficient"


@pytest.mark.parametrize(
    ("operator", "minimum", "state"),
    [
        ("AND", 3, "insufficient"),
        ("OR", 1, "satisfied"),
        ("AT_LEAST", 2, "satisfied"),
        ("AT_LEAST", 3, "insufficient"),
    ],
)
def test_logic(
    operator: Literal["AND", "OR", "AT_LEAST"], minimum: int, state: str
) -> None:
    g = requirements("Required: Python, C++ and SQL.", "fixture").groups[0]
    group = replace(
        g,
        members=tuple(term(s) for s in ("python", "c++", "sql")),
        operator=operator,
        minimum=minimum,
    )
    assert match(group, evidence()).state == state
    partial = replace(
        group,
        operator="AT_LEAST",
        minimum=2,
        members=(term("sql"), term("jax"), term("python")),
    )
    assert match(partial, evidence()).state == "unknown"
    assert (
        match(
            replace(partial, members=(term("python"), term("python"))), evidence()
        ).state
        == "unresolved"
    )


@pytest.mark.parametrize(
    ("source", "body", "name", "state"),
    [
        (
            "674",
            "Deep, hands-on expertise in molecular simulation",
            "molecular simulation",
            "unresolved",
        ),
        (
            "4363",
            "Required Qualifications Demonstrated discipline expertise in computational protein science",
            "computational protein science",
            "unresolved",
        ),
        (
            "1192",
            "Experience in quantum computing or quantum integrated circuit fabrication is not required.",
            "quantum computing",
            "not_required",
        ),
        (
            "1156",
            "Qualifications Expert knowledge of at least one of the fields of quantum machine learning, quantum optimization, quantum chemistry, or quantum information science",
            "quantum optimization",
            "unresolved",
        ),
        (
            "1300",
            "Preferred Experience Engineering projects involving automated test equipment, laboratory instrumentation, or measurement hardware. Precision measurement and metrology.",
            "metrology",
            "unknown",
        ),
        (
            "2020",
            "Advanced proficiency in Python, PyTorch, and distributed GPU training workflows",
            "distributed gpu training workflows",
            "unresolved",
        ),
        (
            "1092",
            "Deep expertise in at least one relevant area—such as machine learning, statistics, econometrics, or causal inference",
            "econometrics",
            "not_required",
        ),
        (
            "2156",
            "Minimum qualifications Working proficiency in SQL, including joins, aggregations, and window functions.",
            "sql",
            "insufficient",
        ),
        (
            "782",
            "Team handling experience is preferred Experience with Excel and Bloomberg is necessary",
            "excel",
            "unknown",
        ),
    ],
)
def test_cases(source: str, body: str, name: str, state: str) -> None:
    parsed = requirements(body, source)
    group = next(g for g in parsed.groups if name in {m.name for m in g.members})
    finding = match(group, evidence())
    c = next(x for x in finding.comparisons if x.term.name == name)
    assert (
        c.state == state
        and body[c.term.mention.start : c.term.mention.end] == c.term.mention.text
    )
    if source in ("1156", "2156", "782"):
        assert group.importance == "mandatory"
    if source == "782":
        assert (
            c.record
            and c.record.practical.level == "working"
            and c.record.practical.origin
        )


def test_pathways() -> None:
    g = requirements(
        "Have deep expertise in at least two of the following: generative modeling, probabilistic inference, uncertainty quantification, geometric deep learning, graph neural networks, optimization, reinforcement learning/control, numerical methods, scientific machine learning, quantum algorithms, or quantum information.",
        "2087",
    ).groups[0]
    assert (
        len(g.members) == 11
        and g.minimum == 2
        and match(g, evidence()).state == "unresolved"
    )
    result = requirements(
        "Strong experience in a systems programming language — Rust, C, C++, or Go - Hands-on with at least one accelerator programming model (CUDA, ROCm, oneAPI Level Zero, TPU, or comparable) COMPENSATION Early Career candidates $160,000",
        "2114",
    )
    assert not result.stage_evidence
    lang, accel = [x for x in result.groups if x.operator == "OR"]
    for group in [
        lang,
        requirements(
            "Basic Requirements - Strong programming ability in Python and C++/Java.",
            "1524",
        ).groups[-1],
    ]:
        assert match(group, evidence()).state != "satisfied"
        assert (
            match(
                replace(group, members=tuple(term(m.name) for m in group.members)),
                evidence(),
            ).state
            == "satisfied"
        )
    assert match(accel, evidence()).state == "unresolved"


def test_adjustment_isolation() -> None:
    profile = load_profile(Path("examples/profile.example.toml"))
    parts = {n: Component((), (), ()) for n in profile.weights}
    parts["skills"] = Component(
        ("python (mentioned)", "sql (mentioned)"),
        ("excel (preferred): not listed in profile",),
        (),
    )
    fit = replace(_combine(parts, profile), version="fit-v3")

    def run(text: str) -> float:
        findings = tuple(
            match(g, evidence()) for g in requirements(text, "test").groups
        )
        result, _ = adjust(fit, findings, profile)
        assert result is not None
        return result

    assert fit.score is not None
    assert (
        run("Required: Working proficiency in SQL.")
        < fit.score
        < run("Preferred: Experience with Excel.")
    )
    for body in [
        "Required: SQL.",
        "Preferred: advanced practical SQL.",
        "Required coursework: Probability or Advanced Statistics.",
        "Working knowledge of Python & SQL Advanced Microsoft Excel skills",
        "Python is not required.",
        "Required: advanced SQL or Python.",
    ]:
        assert run(body) == fit.score
    assert (
        parts["skills"] == fit.components["skills"]
        and len(parts["skills"].matches) == 2
    )


def test_scope_and_negated_specialty() -> None:
    profile = load_profile(Path("examples/profile.example.toml"))
    parts = {n: Component((), (), ()) for n in profile.weights}
    parts["experience"] = Component(
        ("physics (mentioned)",), ("quantum computing (specialization unverified)",), ()
    )
    baseline = replace(_combine(parts, profile), version="fit-v3")
    body = "Experience in quantum computing or quantum integrated circuit fabrication is not required."
    findings = tuple(match(g, evidence()) for g in requirements(body, "1192").groups)
    score, edits = adjust(baseline, findings, profile)
    assert (
        edits
        and score is not None
        and baseline.score is not None
        and score > baseline.score
    )
    assert adjust(replace(baseline, score=None), findings, profile) == (None, ())
    assert baseline.components["experience"].gaps
    courses = requirements(
        "Required coursework: Probability or Advanced Statistics", "demo"
    )
    assert all(g.importance == "uncertain" for g in courses.groups)
    assert all(m.threshold is None for g in courses.groups for m in g.members)
    assert (
        not requirements(
            "not required Intermediate proficiency in Microsoft Excel", "demo"
        )
        .groups[0]
        .negated
    )


def test_duplicate_reviews(capsys: pytest.CaptureFixture[str]) -> None:
    from job_scout.calibration.shadow import Judgment, Row, summarize
    from job_scout.portfolio import Context
    from job_scout.priority import Policy

    ctx = Context("Demo", ["ml"], 71, "strong", "UNKNOWN", "review", "")
    row = Row(ctx, 71, 71, 0.85, 2, "test", ())
    reviews = {1: [Judgment("first", 1), Judgment("second", 3)]}
    summarize({1: row}, reviews, Policy())
    report = capsys.readouterr().out
    assert "Reviewed 1 judgments 2" in report
    assert (
        "Unique any grade 2-3 trial 1" in report
        and "Unique any grade 0-1 trial 1" in report
    )
