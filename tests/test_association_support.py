"""Synthetic, offline action and scope checks."""

from dataclasses import replace
from pathlib import Path

import pytest

from job_scout.calibration import association_support as support
from job_scout.calibration.association_reviews import Decision, Reviews
from job_scout.calibration.associations import Kind, Library, Link, Project
from job_scout.calibration.evidence import Competency, Dimension, ExperimentalEvidence
from job_scout.calibration.experience import Citation, Experience, Record, Review


def sample(
    skill: str, *texts: str, kind: Kind = "tool", none: bool = False
) -> tuple[ExperimentalEvidence, Reviews]:
    d = Dimension("none" if none else "working", True, None)
    inv = ExperimentalEvidence(
        {skill: Competency(skill, d, d)}, "fixture", {}, frozenset(), frozenset()
    )
    projects = []
    links = []
    records = {}
    for i, text in enumerate(texts):
        k = f"R{i}"
        projects.append(
            Project(
                k,
                "demo",
                "same-study" if len(texts) > 1 else "standalone",
                k,
                "fixture",
            )
        )
        cite = Citation("demo", "fixture", 0, 4, "Demo")
        x = Experience(
            k, cite, cite, "project", "unknown", "Demo", "project only", (), (), ()
        )
        records[k] = Record(x, Review(k, "user-confirmed", personal_contribution=text))
        links.append(
            Link(k, skill, kind, "statement", 0, text, "Not a source of truth")
        )
    return inv, Reviews(Library(records, tuple(projects), tuple(links), 1), ())


@pytest.mark.parametrize(
    ("skill", "text", "expected"),
    [
        ("tensorflow", "Trained a model using TensorFlow.", "supported"),
        ("tensorflow", "Trained a model using PyTorch.", "unsupported"),
        ("tensorflow", "I did not use TensorFlow.", "unsupported"),
        (
            "tensorflow",
            "Watched a colleague who trained a model using TensorFlow.",
            "unsupported",
        ),
        (
            "tensorflow",
            "Trained using PyTorch rather than using TensorFlow.",
            "unsupported",
        ),
        ("python", "Built a Python application.", "supported"),
        ("python", "Built documentation for a Python application.", "unsupported"),
        (
            "python",
            "Built a prototype, while another engineer wrote a Python application.",
            "unsupported",
        ),
        ("geant4", "Used Geant4 simulation software.", "supported"),
        ("geant4", "Used another simulation package.", "unsupported"),
    ],
)
def test_actions(skill: str, text: str, expected: str) -> None:
    inv, history = sample(skill, text)
    (f,) = support.classify(inv, history)
    assert f.status == expected and f.origin == "automatic"
    assert f.reference.status == "proposed" and f.reference.link.quote == text
    assert not history.current()


@pytest.mark.parametrize("skill", ["gradient boosting", "control systems"])
def test_rejection(skill: str) -> None:
    inv, h = sample(
        skill, "Built a decision tree for hardware automation.", kind="practical"
    )
    assert support.classify(inv, h)[0].status != "supported"
    d = Decision("R0", skill, "rejected", "Other activity", "Not established")
    assert support.classify(inv, replace(h, history=((d,),))) == ()


def test_precedence() -> None:
    inv, h = sample("python", "Built a Python application.")
    for outcome in ("direct", "restricted", "rejected", "transferable"):
        d = Decision("R0", "python", outcome, "User statement", "Scope")
        assert support.classify(inv, replace(h, history=((d,),))) == ()


def test_scoped_method() -> None:
    inv, h = sample(
        "decision trees", "Trained boosted decision trees.", kind="practical"
    )
    (f,) = support.classify(inv, h)
    assert f.status == "supported" and "variant unspecified" in f.reason
    inv, h = sample(
        "monte carlo particle transport",
        "Constructed geometry and simulated interactions with neutrons. Used established Monte Carlo methods rather than inventing new models.",
        kind="practical",
    )
    assert support.classify(inv, h)[0].status == "supported"


def test_uncertainty() -> None:
    for kind in ("uncertain", "transferable"):
        inv, h = sample("python", "Built a Python application.", kind=kind)
        assert support.classify(inv, h)[0].status == "clarification"
    inv, h = sample("python", "Built a Python application.", none=True)
    assert support.classify(inv, h)[0].status == "clarification"
    assert inv.competencies["python"].practical.level == "none"


def test_context_and_forgery() -> None:
    inv, h = sample("python", "Nobody built a Python application.")
    link = h.library.links[0]
    for change in (replace(link, quote="Invented"), replace(link, skill="py")):
        with pytest.raises(ValueError):
            support.classify(
                inv, replace(h, library=replace(h.library, links=(change,)))
            )
    clipped = replace(link, start=7, quote=link.quote[7:])
    assert (
        support.classify(inv, replace(h, library=replace(h.library, links=(clipped,))))[
            0
        ].status
        == "clarification"
    )


def test_cross_reference() -> None:
    inv, h = sample(
        "geant4",
        "Used Geant4 simulation software.",
        "This record describes the same Geant4 study documented in R0.",
        "The same Geant4 study documented in R9.",
    )
    a, b, c = support.classify(inv, h)
    assert b.status == "supported" and b.corroboration == a.reference
    assert c.status == "unsupported"
    assert support.projects((a, b, c, a), "geant4") == ("demo",)
    stages = tuple(replace(p, relation="program-stage") for p in h.library.projects)
    assert (
        support.classify(inv, replace(h, library=replace(h.library, projects=stages)))[
            1
        ].status
        == "unsupported"
    )


def test_private_replay(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(support, "ROOT", tmp_path / "report")
    inv, h = sample("python", "Built a Python application.")
    fs = support.classify(inv, h)
    path = Path(support.publish(fs, h, inv))
    assert path == Path(support.publish(fs, h, inv))
    assert all(not p.stat().st_mode & 0o077 for p in path.iterdir())
    assert "Built a Python application." in (path / "review.md").read_text()
    with pytest.raises(ValueError):
        support.publish((replace(fs[0], status="unsupported"),), h, inv)
    (path / "review.md").write_text("tampered")
    with pytest.raises(ValueError):
        support.publish(fs, h, inv)
