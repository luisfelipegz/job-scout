"""Synthetic description and canonical market regression cases."""

import pytest

from job_scout.models import JobPosting
from job_scout.skills.cli import explain, report
from job_scout.skills.extract import extract
from job_scout.skills.market import Posting, Snapshot, demand, quality


def test_terms_and_evidence() -> None:
    text = "Requirements: C plus plus, torch, Monte Carlo methods. Preferred: C++ and PyTorch. Monte Carlo simulation."
    hits = extract(text)
    assert set(hits) == {"c++", "pytorch", "monte carlo"}
    assert hits["c++"].term == "C plus plus"
    assert all(e.kind == "required" and e.term in e.excerpt for e in hits.values())
    assert (
        extract("Required: C++ and Monte Carlo simulation.")["monte carlo"].term
        == "Monte Carlo simulation"
    )


def test_related_and_optional() -> None:
    hits = extract(
        "Machine learning is required. PyTorch preferred. Qualifications: Deep learning, PostgreSQL and TensorFlow."
    )
    assert {k: e.kind for k, e in hits.items()} == {
        "machine learning": "required",
        "pytorch": "preferred",
        "deep learning": "requested",
        "postgresql": "requested",
        "tensorflow": "requested",
    }
    assert set(extract("Preferred: PostgreSQL, SQL, Python, PyTorch.")) == {
        "postgresql",
        "sql",
        "python",
        "pytorch",
    }


@pytest.mark.parametrize(
    ("text", "skill", "kind"),
    [
        (
            "Company overview: We build machine learning tools. Requirements: SQL.",
            "machine learning",
            "context",
        ),
        (
            "About us: Our platform uses Python. Responsibilities: Develop SQL queries.",
            "sql",
            "requested",
        ),
        ("We use PyTorch for customer research.", "pytorch", "context"),
        ("Python is not required.", "python", "context"),
        ("Requirements: AWS certification.", "aws", "context"),
        ("Requirements: PhD in materials science.", "materials science", "context"),
        ("Minimum qualifications: Python or Java.", "python", "requested"),
        (
            "Experience in experimental design and causal inference.",
            "causal inference",
            "requested",
        ),
        ("Required: device characterization and photonics.", "photonics", "required"),
        (
            "Must know stochastic calculus and options pricing.",
            "options pricing",
            "required",
        ),
        (
            "Preferred qualifications: optical design and finite element analysis.",
            "finite element analysis",
            "preferred",
        ),
        (
            "Responsibilities: Develop parallel computing systems using MPI.",
            "mpi",
            "requested",
        ),
        ("Experience with Cadence Virtuoso tools.", "cadence", "requested"),
        ("Physical hazards that include cryogenics.", "cryogenics", "context"),
        ("Requirements: programming in R and Python.", "r", "required"),
    ],
)
def test_strength(text: str, skill: str, kind: str) -> None:
    assert extract(text)[skill].kind == kind


def test_noise() -> None:
    assert not extract(
        "R&D, grade R. Experience with weekly cadence. Go to market. 50 ML. Use a welding torch."
    )
    assert not extract(
        "Must have 5 years of industry leadership, PhD, export clearance and US work authorization."
    )
    assert not extract("")
    assert set(extract("Required: numerical methods and scientific computing.")) == {
        "numerical methods",
        "scientific computing",
    }


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (None, "missing"),
        ("  ", "missing"),
        ("Python preferred", "short"),
        ("Experience with simulation. " * 10 + "…", "possible truncation"),
    ],
)
def test_quality(text: str | None, expected: str) -> None:
    assert quality(text) == expected


def test_weighting_overlap_and_stability() -> None:
    posts = []
    for i in range(11):
        text = (
            "Required: Python and Python."
            if i < 10
            else "Company description: We build Python tools."
        )
        employer = "Large" if i < 10 else "Small"
        job = JobPosting(
            "lever",
            employer,
            str(i),
            employer,
            "Researcher",
            f"https://example.org/{i}",
        )
        posts.append(
            Posting(
                i,
                employer,
                job,
                {"lever"},
                {"ml", "physics"},
                i == 0,
                i == 0,
                "usable",
                extract(text),
            )
        )
    (d,) = demand(posts)
    assert len(d.posts) == 10 and d.employers == {"Large": 10}
    assert d.balanced == pytest.approx(0.5)
    assert d.areas == {"ml": 10, "physics": 10}
    s = Snapshot("test", 11, posts)
    assert report(s) == report(s)
    assert "Python and Python" in explain(posts, "python", 1)


def test_branding_after_qualifications() -> None:
    text = (
        "Preferred qualifications: Linux. About Example Labs "
        "Developers get fast inference and reinforcement learning services. "
        "We leverage machine learning. Requirements: work around industrial hazards including cryogenics."
    )
    hits = extract(text)
    assert hits["linux"].kind == "preferred"
    assert all(
        hits[k].kind == "context"
        for k in ("machine learning", "reinforcement learning", "cryogenics")
    )


def test_programming_context_and_product_pitch() -> None:
    hits = extract(
        "About the role: Written software in Python or Go. We build simulation tools. Requirements: Experience with C-level presentations."
    )
    assert hits["go"].kind == "requested"
    assert hits["simulation"].kind == "context"
    assert "c" not in hits


def test_example_stack_and_downstream_product() -> None:
    hits = extract(
        "Required: experience with simulation tools (COMSOL, ANSYS). Design instruments feeding the machine learning models."
    )
    assert hits["simulation"].kind == "required"
    assert hits["ansys"].kind == "requested"
    assert hits["machine learning"].kind == "context"
