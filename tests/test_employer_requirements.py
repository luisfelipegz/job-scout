"""Short employer excerpts exercise rules without requiring private data."""

import pytest

from job_scout.calibration.requirements import Group, interpret


def parse(source: str, body: str) -> tuple[Group, ...]:
    result = interpret(body, source=source)
    assert result.source == source
    assert result.groups == interpret(body, source="same text").groups
    assert result.groups and result.version == "employer-1"
    for g in result.groups:
        for span in (g.clause, g.section, g.cue, *(m.mention for m in g.members)):
            if span:
                assert body[span.start : span.end] == span.text
    return result.groups


def names(g: Group) -> list[str]:
    return [m.name for m in g.members]


def test_rigetti() -> None:
    body = "Experience in quantum computing or quantum integrated circuit fabrication is not required."
    (g,) = parse("1192", "Required Qualifications " + body)
    assert g.negated and g.importance == "not_required" and g.operator == "OR"
    assert g.cue and g.cue.text == "not required"
    assert names(g) == ["quantum computing", "quantum integrated circuit fabrication"]


def test_matx() -> None:
    body = (
        "WHO YOU ARE - Strong experience in a systems programming language — Rust, C, C++, or Go — including memory management, allocator design, and FFI/ABI work - "
        "Hands-on with at least one accelerator programming model (CUDA, ROCm, oneAPI Level Zero, TPU, or comparable) — enough to reason about device memory, async execution, "
        "COMPENSATION Career length is only a guideline for compensation. - Early Career - $160,000 - $250,000 + equity"
    )
    _, lang, model, options = parse("2114", body)
    assert names(lang) == ["rust", "c", "c++", "go"] and lang.operator == "OR"
    assert names(model) == ["accelerator programming model"]
    assert names(options) == ["cuda", "rocm", "oneapi level zero", "tpu", "comparable"]
    assert options.operator == "OR" and model.clause == options.clause != lang.clause
    assert not interpret(body, source="2114").stage_evidence
    assert interpret("Early career applicants welcome.", source="demo").stage_evidence


def test_genesis() -> None:
    groups = parse(
        "674",
        "Deep, hands-on expertise in molecular simulation, including MD, enhanced sampling, and/or free energy methods using tools such as GROMACS, AMBER, OpenMM, or NAMD",
    )
    specialist = groups[0].members[0]
    assert specialist.name == "molecular simulation" and specialist.canonical_id is None
    assert specialist.dimension == "practical" and specialist.threshold is None
    assert groups[-1].example and groups[-1].importance == "uncertain"
    assert all("simulation" not in names(g) for g in groups)


def test_abbvie() -> None:
    (g,) = parse(
        "4363",
        "Required Qualifications Demonstrated discipline expertise in computational protein science, biologics discovery or development, AI/ML, and predictive modeling.",
    )
    assert g.operator == "AND" and g.importance == "mandatory"
    assert names(g)[0] == "computational protein science"
    assert g.members[0].canonical_id is None and "machine learning" not in names(g)


def test_sygaldry() -> None:
    (g,) = parse(
        "2087",
        "Have deep expertise in at least two of the following: generative modeling, probabilistic inference, uncertainty quantification, geometric deep learning, graph neural networks, optimization, reinforcement learning/control, numerical methods, scientific machine learning, quantum algorithms, or quantum information.",
    )
    assert len(g.members) == 11 and g.minimum == 2 and g.operator == "AT_LEAST"
    assert "quantum algorithms" in names(g) and "machine learning" not in names(g)


def test_quera() -> None:
    (g,) = parse(
        "1156",
        "Expert knowledge of at least one of the fields of quantum machine learning, quantum optimization, quantum chemistry, or quantum information science",
    )
    assert g.operator == "OR" and g.minimum == 1 and len(g.members) == 4
    assert all(m.name.startswith("quantum ") for m in g.members)


def test_sitime() -> None:
    groups = parse(
        "1300",
        "Preferred Experience Engineering projects involving automated test equipment, laboratory instrumentation, or measurement hardware. Motivated to develop long-term expertise in precision measurement, hardware, RF/mixed-signal characterization, and metrology.",
    )
    assert {"instrumentation", "metrology"} <= {
        m.canonical_id for g in groups for m in g.members
    }
    assert all(g.importance == "preferred" for g in groups)


def test_language_pair() -> None:
    first, pair = parse(
        "1524",
        "Basic Requirements - Strong programming ability in Python and C++/Java.",
    )
    assert names(first) == ["python"] and names(pair) == ["c++", "java"]
    assert pair.operator == "OR" and pair.importance == "mandatory"


def test_tower() -> None:
    core, language, cpp, *_ = parse(
        "2020",
        "including attention-based models, RNNs, and state-space models Advanced proficiency in Python, PyTorch, and distributed GPU training workflows Proficiency in an object-oriented programming language, with a strong preference for C++, alongside working knowledge of Linux/Unix environments",
    )
    assert not core.example and core.members[0].threshold == "advanced"
    assert names(language) == ["object oriented programming language"]
    assert names(cpp) == ["c++"] and cpp.importance == "preferred"


def test_quantco() -> None:
    (g,) = parse(
        "1092",
        "Deep expertise in at least one relevant area—such as machine learning, statistics, econometrics, or causal inference—and an interest in learning and working beyond it.",
    )
    assert g.operator == "OR" and g.example and g.importance == "uncertain"
    assert names(g) == [
        "machine learning",
        "statistics",
        "econometrics",
        "causal inference",
    ]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Python is not required and SQL is required.", ["not_required", "mandatory"]),
        (
            "No prior experience with CUDA is required. Python preferred.",
            ["not_required", "preferred"],
        ),
        ("Required: Python and SQL; Rust is optional.", ["mandatory", "preferred"]),
        (
            "Required: ML frameworks such as PyTorch or TensorFlow.",
            ["mandatory", "uncertain"],
        ),
        ("We use SQL. CUDA might be required.", ["uncertain", "uncertain"]),
        ("Required: Python or Rust and SQL.", ["uncertain"]),
        (
            "Python is mandatory but SQL is not necessary.",
            ["mandatory", "not_required"],
        ),
        ("Design requirements change. We use Python.", ["uncertain"]),
        ("Required: Python. Preferred: SQL.", ["mandatory", "preferred"]),
    ],
)
def test_scope(text: str, expected: list[str]) -> None:
    assert [g.importance for g in parse("demo", text)] == expected


def test_modifiers() -> None:
    groups = parse(
        "demo",
        "Required: advanced practical Python. Preferred: basic theoretical knowledge of SQL. Practical and theoretical knowledge of CUDA. Strong hardware-software co-design.",
    )
    assert [(g.members[0].dimension, g.members[0].threshold) for g in groups] == [
        ("practical", "advanced"),
        ("theoretical", "basic"),
        ("ambiguous", None),
        ("unspecified", None),
    ]
    assert groups[-1].uncertainty and names(groups[-1]) == [
        "hardware software co design"
    ]


def test_shared_modal_with_separate_alternative() -> None:
    first, second = parse("demo", "Must have Python and either SQL or Java.")
    assert first.importance == second.importance == "mandatory"
    assert second.operator == "OR" and names(second) == ["sql", "java"]


def test_open_alternatives() -> None:
    (group,) = parse("demo", "Required: experience with Python or equivalent.")
    assert group.operator == "OR" and group.members[-1].canonical_id is None
    assert "open or unresolved alternatives" in group.uncertainty
    (unknown,) = parse("demo", "Required: Python or NewLanguage.")
    assert unknown.operator == "unresolved" and unknown.importance == "uncertain"


def test_unrelated_predicates() -> None:
    first, second = parse(
        "demo", "A degree is not required to use Python. Requirements: We use SQL."
    )
    assert first.importance == second.importance == "uncertain"
    assert not first.negated


def test_compensation_scope_ends_at_qualification_heading() -> None:
    result = interpret(
        "Benefits: Early Career candidates receive a bonus. Required Qualifications: Python.",
        source="demo",
    )
    assert not result.stage_evidence
    assert result.groups[0].importance == "mandatory"
