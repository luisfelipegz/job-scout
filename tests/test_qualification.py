"""Offline qualification contracts with fictional source records."""

from dataclasses import replace
from typing import Any

import pytest

from job_scout.calibration.association_reviews import Decision, Outcome, Reviews
from job_scout.calibration.associations import Library, Link, Project
from job_scout.calibration.evidence import (
    Competency,
    Dimension,
    ExperimentalEvidence,
    Origin,
)
from job_scout.calibration.experience import Citation, Experience, Record, Review
from job_scout.calibration.qualification import (
    Contracts,
    InvalidEvidence,
    Requirement,
    Scope,
)

CASES: tuple[tuple[str, Outcome, str, str], ...] = (
    (
        "statistical inference",
        "restricted",
        "Reinterpreted existing intervals",
        "No original estimator",
    ),
    ("mathematical modeling", "restricted", "Edited notation", "No original model"),
    (
        "risk modeling",
        "transferable",
        "Estimated equipment failures",
        "No commercial finance",
    ),
    ("gradient boosting", "rejected", "Used a tree", "Boosting variant unknown"),
    ("control systems", "rejected", "Automated a relay", "No feedback algorithm"),
)


def fixture() -> tuple[ExperimentalEvidence, Reviews]:
    skills = [
        "python",
        "cuda",
        "gpu computing",
        "simulation",
        "molecular dynamics",
        *(x[0] for x in CASES),
    ]
    practical = Dimension("none", True, Origin(1, "fixture", "manual"))
    theory = Dimension("advanced", True, Origin(2, "fixture", "manual"))
    inv = ExperimentalEvidence(
        {k: Competency(k, practical, theory) for k in skills},
        "fixture",
        {"py": frozenset({"python"})},
        frozenset(),
        frozenset(),
    )
    records = {}
    projects = []
    links = []
    decisions = []
    for i in range(6):
        k = f"fixture-{i}"
        cite = Citation("fixture", "hash", 0, 6, "Python")
        text = f"Task {i} used CUDA."
        x = Experience(
            k,
            cite,
            cite,
            "project",
            "unknown",
            "Python",
            "project only",
            (),
            ("python",),
            (),
        )
        records[k] = Record(x, Review(k, "user-confirmed", personal_contribution=text))
        projects.append(
            Project(
                k,
                "study" if i < 2 else "program" if i < 5 else "other",
                "same-study" if i < 2 else "program-stage" if i < 5 else "standalone",
                k,
                "fixture",
            )
        )
        links.extend(
            [
                Link(k, "python", "tool", "cv", 0, "Python", "original", "original"),
                Link(k, "cuda", "tool", "statement", 0, text, "usage"),
            ]
        )
        if i < 5:
            decisions.append(
                Decision(k, "cuda", "direct", text, "Local task only", "Expert")
            )
    for skill, outcome, activity, limit in CASES:
        k = "fixture-5"
        extra = activity + "."
        row = records[k]
        previous = row.review.personal_contribution or ""
        records[k] = replace(
            row, review=replace(row.review, personal_contribution=previous + extra)
        )
        links.append(
            Link(k, skill, "uncertain", "statement", len(previous), extra, "candidate")
        )
        decisions.append(Decision(k, skill, outcome, activity, limit))
    lib = Library(records, tuple(projects), tuple(links), 6)
    return inv, Reviews(lib, (tuple(decisions),))


@pytest.fixture
def contract() -> Contracts:
    return Contracts(*fixture())


def test_deduplication(contract: Contracts) -> None:
    result = contract.evaluate(Requirement("cuda", minimum_projects=3))
    assert result.status == "not established"
    assert result.projects == ("program", "study") and len(result.claims) == 5
    assert contract.projects(result.claims * 3) == result.projects
    assert len({c.reference.project.work_id for c in result.claims}) == 4
    assert (
        contract.evaluate(Requirement("cuda", minimum_projects=2)).status
        == "established"
    )
    contract.validate_result(result)
    for forged in (
        replace(result, status="established"),
        replace(result, projects=("study", "study", "program")),
        replace(result, claims=result.claims * 2),
        replace(result, version="unknown"),
    ):
        with pytest.raises(InvalidEvidence):
            contract.validate_result(forged)


@pytest.mark.parametrize(("skill", "outcome", "activity", "limit"), CASES)
def test_attribution(
    contract: Contracts, skill: str, outcome: str, activity: str, limit: str
) -> None:
    assert contract.evaluate(Requirement(skill)).status == "not established"
    if outcome == "rejected":
        assert contract.references["fixture-5", skill].status == "rejected"
        with pytest.raises(InvalidEvidence):
            contract.claim("fixture-5", skill)
        return
    scope: Scope = "restricted" if outcome == "restricted" else "transferable"
    result = contract.evaluate(Requirement(skill, scope))
    assert result.status == "established"
    (c,) = result.claims
    assert (c.contribution, c.limitation) == (activity, limit)
    contract.validate_claim(c)
    for forgery in (
        replace(c, limitation=""),
        replace(c, contribution="Invented independent development"),
        replace(c, reference=replace(c.reference, status="direct")),
    ):
        with pytest.raises(InvalidEvidence):
            contract.validate_claim(forgery)


def test_inventory_is_separate(contract: Contracts) -> None:
    rating = contract.competency("cuda")
    contract.validate_rating(rating)
    assert contract.evaluate(Requirement("cuda")).status == "established"
    assert rating.practical.level == "none" and rating.theoretical.level == "advanced"
    for changed in [
        replace(rating, practical=rating.theoretical),
        replace(rating, theoretical=replace(rating.theoretical, level="expert")),
        replace(rating, practical=replace(rating.practical, origin=None)),
    ]:
        with pytest.raises(InvalidEvidence):
            contract.validate_rating(changed)
    assert not contract.evaluate(Requirement("gpu computing")).claims
    assert contract.evaluate(Requirement("python")).status == "not established"


@pytest.mark.parametrize(
    "pair",
    [
        ("unknown", "cuda"),
        ("fixture-5", "cuda"),
        ("fixture-0", "python"),
        ("fixture-0", "py"),
        ("fixture-1", "CUDA"),
        ("fixture-1", "risk modeling"),
    ],
)
def test_bad_pairs(contract: Contracts, pair: tuple[str, str]) -> None:
    with pytest.raises(InvalidEvidence):
        contract.claim(*pair)


def test_citation_contamination(contract: Contracts) -> None:
    c = contract.claim("fixture-0", "cuda")
    ref = c.reference
    for bad in [
        replace(ref, link=replace(ref.link, quote="Other")),
        replace(ref, source_sha256="fake"),
        replace(ref, link=replace(ref.link, start=1)),
        replace(ref, project=contract.claim("fixture-2", "cuda").reference.project),
        replace(ref, decision_revision=5),
        replace(ref, experience_revision=2),
        replace(ref, link=replace(ref.link, skill="python")),
    ]:
        with pytest.raises(InvalidEvidence):
            contract.projects([replace(c, reference=bad)])


def test_new_rejection_invalidates_prior_claim(contract: Contracts) -> None:
    inv, history = fixture()
    rejection = Decision(
        "fixture-0", "cuda", "rejected", "Observed only", "No direct use"
    )
    revised = Contracts(inv, replace(history, history=(*history.history, (rejection,))))
    with pytest.raises(InvalidEvidence):
        revised.validate_claim(contract.claim("fixture-0", "cuda"))
    assert revised.claim("fixture-1", "cuda").reference.decision_revision == 1


@pytest.mark.parametrize(
    "options",
    [
        {"minimum_projects": 0},
        {"minimum_projects": True},
        {"scope": "rejected"},
        {"scope": "proposed"},
    ],
)
def test_invalid_requirements(contract: Contracts, options: dict[str, Any]) -> None:
    with pytest.raises(InvalidEvidence):
        contract.evaluate(Requirement("cuda", **options))


def test_invalid_sources() -> None:
    inv, history = fixture()
    lib = history.library
    with pytest.raises(ValueError):
        Contracts(inv, replace(history, library=replace(lib, links=lib.links[:-1])))
    with pytest.raises(ValueError):
        Contracts(replace(inv, _ambiguous=frozenset({"cuda"})), history)


def test_unknown_inventory_and_proposal_do_not_supply_each_other() -> None:
    inv, history = fixture()
    skill = inv.competencies["cuda"]
    unknown = replace(skill, practical=Dimension("unknown", False, None))
    contract = Contracts(
        replace(inv, competencies={**inv.competencies, "cuda": unknown}), history
    )
    contract.validate_rating(unknown)
    with pytest.raises(InvalidEvidence):
        contract.validate_rating(skill)
    assert contract.references["fixture-5", "cuda"].status == "proposed"
    assert contract.competency("cuda").practical.level == "unknown"
    assert contract.evaluate(Requirement("cuda")).status == "established"
    assert (
        contract.evaluate(Requirement("cuda", "transferable")).status
        == "not established"
    )


def test_same_skill_different_scope_cannot_be_pooled() -> None:
    inv, history = fixture()
    change = Decision(
        "fixture-5",
        "cuda",
        "transferable",
        "Related workflows",
        "No firsthand tool use",
    )
    contract = Contracts(inv, replace(history, history=(*history.history, (change,))))
    direct = contract.evaluate(Requirement("cuda", minimum_projects=3))
    adjacent = contract.evaluate(Requirement("cuda", "transferable"))
    assert direct.status == "not established"
    assert adjacent.projects == ("other",)
    with pytest.raises(InvalidEvidence):
        contract.validate_result(
            replace(
                direct, claims=direct.claims + adjacent.claims, status="established"
            )
        )
