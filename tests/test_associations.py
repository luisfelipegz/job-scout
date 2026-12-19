"""Fictional records only."""

from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from job_scout.calibration import association_reviews as reviews
from job_scout.calibration import associations
from job_scout.calibration.associations import (
    Library,
    Link,
    Project,
    fingerprint,
    validate,
)
from job_scout.calibration.evidence import Competency, Dimension, ExperimentalEvidence
from job_scout.calibration.experience import Citation, Experience, Record, Review


def inventory() -> ExperimentalEvidence:
    d = Dimension("none", True, None)
    return ExperimentalEvidence(
        {k: Competency(k, d, d) for k in ("python", "cuda", "gpu computing")},
        "test",
        {"py": frozenset({"python"})},
        frozenset(),
        frozenset(),
    )


def library() -> Library:
    records = {}
    projects = []
    links = []
    for i in range(6):
        k = f"demo{i}"
        cite = Citation("fixture", "hash", 0, 6, "Python")
        statement = f"Test {i} used CUDA."
        x = Experience(
            k,
            cite,
            cite,
            "research",
            "unknown",
            "Python",
            "unknown",
            (),
            ("python",),
            (),
        )
        records[k] = Record(
            x, Review(k, "user-confirmed", personal_contribution=statement)
        )
        if i < 2:
            projects.append(Project(k, "shared", "same-study", k, "Explicit duplicate"))
        elif i < 5:
            projects.append(
                Project(k, "program", "program-stage", k, "Explicit program")
            )
        else:
            projects.append(Project(k, k, "standalone", k, "No relationship"))
        links.append(
            Link(k, "python", "tool", "cv", 0, "Python", "mention", "original")
        )
        if i < 2:
            links.append(
                Link(
                    k,
                    "cuda",
                    "uncertain",
                    "statement",
                    7,
                    statement[7:],
                    "Scope unclear",
                )
            )
    return Library(records, tuple(projects), tuple(links), 1)


def test_retrieval() -> None:
    lib = library()
    inv = inventory()
    validate(lib, inv)
    groups = lib.grouped("python")
    assert len(groups) == 3 and len(groups["program"]) == 3
    assert len(groups["shared"]) == 1 and len(groups["shared"]["shared"]) == 2
    assert len(groups["demo5"]) == 1
    assert not lib.grouped("cuda")
    matches = lib.grouped("cuda", include_proposals=True)
    assert list(matches) == ["shared"]
    assert len(matches["shared"]["shared"]) == 2
    assert not lib.grouped("gpu computing", include_proposals=True)
    assert inv.competencies["cuda"].practical.level == "none"
    assert "uncertain" in lib.report("cuda") and "demo5" not in lib.report("cuda")


@pytest.mark.parametrize(
    "field,value",
    [
        ("skill", "py"),
        ("skill", "CUDA"),
        ("skill", "missing"),
        ("quote", ""),
        ("quote", "test"),
        ("start", -1),
        ("start", False),
        ("record_id", "demo4"),
        ("record_id", "absent"),
        ("source", "cv"),
        ("kind", "expert"),
        ("status", "confirmed"),
        ("rationale", ""),
    ],
)
def test_invalid(field: str, value: Any) -> None:
    lib = library()
    bad = replace(lib.links[1], **{field: value})
    with pytest.raises(ValueError):
        validate(replace(lib, links=(bad, *lib.links[2:])), inventory())


def test_integrity() -> None:
    lib = library()
    for invalid in [
        replace(lib, links=lib.links + lib.links[:1]),
        replace(lib, links=lib.links[1:]),
        replace(lib, projects=lib.projects[:-1]),
        replace(lib, projects=lib.projects + lib.projects[:1]),
        replace(
            lib,
            projects=(
                replace(lib.projects[0], relation="standalone"),
                *lib.projects[1:],
            ),
        ),
        replace(
            lib,
            projects=(
                *lib.projects[:2],
                replace(lib.projects[2], stage="demo3"),
                *lib.projects[3:],
            ),
        ),
    ]:
        with pytest.raises(ValueError):
            validate(invalid, inventory())
    row = lib.records["demo0"]
    for review in [
        replace(row.review, status="draft"),
        replace(row.review, personal_contribution="New statement"),
    ]:
        records = dict(lib.records, demo0=replace(row, review=review))
        assert fingerprint(lib.records) != fingerprint(records)
        with pytest.raises(ValueError):
            validate(replace(lib, records=records), inventory())


def test_review_history(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    lib = library()
    monkeypatch.setattr(reviews, "ROOT", tmp_path / "reviews")
    monkeypatch.setattr(associations, "read_library", lambda: lib)
    first = reviews.Decision(
        "demo0", "cuda", "rejected", "Wrote device checks.", "No kernel programming."
    )
    reviews.append((first,), expected_revision=0)
    result = reviews.read()
    assert result.current() == {first.pair: first}
    assert result.counts() == {"original": 6, "rejected": 1, "proposed": 1}
    assert result.library.grouped() == lib.grouped()
    assert first.contribution in result.report()
    path = reviews.ROOT / "review-000001.json"
    original = path.read_bytes()
    assert not path.stat().st_mode & 0o077
    with pytest.raises(ValueError):
        reviews.append((first,), expected_revision=0)
    correction = replace(
        first, outcome="restricted", proficiency_statement="Introductory use only"
    )
    reviews.append((correction,), expected_revision=1)
    assert path.read_bytes() == original
    result = reviews.read()
    assert result.history == ((first,), (correction,))
    assert result.current()[first.pair] == correction
    assert result.library == lib and result.library.links[1].status == "proposed"
    assert reviews.main(["verify"]) == 0
    monkeypatch.setattr(associations, "read_library", lambda: replace(lib, revision=2))
    with pytest.raises(ValueError):
        reviews.read()


def test_decision_scope() -> None:
    lib = library()
    d = reviews.Decision(
        "demo0", "cuda", "direct", "Used a tool", "Limited usage", "Basic"
    )
    reviews.validate(lib, (d,))
    assert inventory().competencies["cuda"].practical.level == "none"
    for batch in [
        (),
        (d, d),
        (replace(d, skill="python"),),
        (replace(d, skill="CUDA"),),
        (replace(d, record_id="demo2"),),
        (replace(d, limitation=" "),),
    ]:
        with pytest.raises(ValueError):
            reviews.validate(lib, batch)
    links = list(lib.links)
    links[1] = replace(links[1], kind="transferable")
    indirect = replace(lib, links=tuple(links))
    with pytest.raises(ValueError):
        reviews.validate(indirect, (d,))
    reviews.validate(indirect, (replace(d, outcome="transferable"),))
    reviews.validate(indirect, (replace(d, outcome="restricted"),))
