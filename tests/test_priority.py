"""Offline regression tests for technical and application views."""

from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import pytest

from job_scout.__main__ import main
from job_scout.comparison import compare
from job_scout.filtering import evaluate
from job_scout.models import FetchResult, JobPosting
from job_scout.preferences import Constraints, Search
from job_scout.priority import Policy, geography, load_policy, prioritize, seniority
from job_scout.profile import load_profile
from job_scout.technical import technical, technical_text
from job_scout.views import Opportunity, select

ROOT = Path(__file__).parents[1]
PROFILE = ROOT / "examples/profile.example.toml"
P = load_profile(PROFILE)
POLICY = Policy()
BASE = JobPosting(
    "lever",
    "example",
    "one",
    "Example",
    "Research Scientist",
    "https://example.org",
    "Boston, MA",
    "PhD. Research in machine learning, optimization, data analysis. Python, SQL, NumPy and PyTorch.",
)


@pytest.mark.parametrize(
    ("location", "body", "state"),
    [
        ("USA", "", "yes"),
        ("Berlin, Germany", "", "no"),
        ("Remote - United States", "", "yes"),
        ("Remote", "Work remotely from the U.S.", "yes"),
        ("Remote", "Candidates must be based in Canada.", "no"),
        ("Remote", "We have a US office.", "review"),
        ("Remote", "We are based in the US.", "review"),
        ("Remote", "Must be authorized to work in the United States.", "review"),
        ("Remote", "You cannot work outside the US.", "yes"),
        ("Remote", "Remote from anywhere within the United States.", "yes"),
        ("Remote", "Open to candidates outside the US only.", "no"),
        ("Remote - US time zones", "", "review"),
        ("Remote - Canada", "", "no"),
        ("Remote", "US work authorization required.", "review"),
        ("Remote", "Candidates may work from the United States.", "yes"),
        ("Remote - USA", "Must be located in Canada.", "review"),
        ("Portland", "", "review"),
        ("", "", "review"),
    ],
)
def test_location(location: str, body: str, state: str) -> None:
    assert (
        geography(replace(BASE, location=location, description=body), POLICY).state
        == state
    )


@pytest.mark.parametrize(
    ("title", "body", "state"),
    [
        ("Senior Research Scientist", "Doctoral research qualifies.", "yes"),
        (
            "Senior Research Scientist",
            "PhD research counts toward this requirement.",
            "yes",
        ),
        ("Lead Engineer", "Five years of post-PhD industry experience required.", "no"),
        ("Principal Scientist", "You will lead a team of researchers.", "no"),
        ("Director", "Manage 6 engineers.", "no"),
        ("Staff Engineer", "8+ years of commercial experience.", "no"),
        ("Manager", "No direct reports.", "review"),
        ("Lead Engineer", "5 years of experience.", "review"),
        (
            "Applied Scientist",
            "1 year industry experience (post Masters or PhD).",
            "review",
        ),
        (
            "Graduate Quantitative Researcher",
            "Current university student graduating in 2027.",
            "review",
        ),
        ("Quantitative Researcher", "PhD required.", "yes"),
        (
            "Research Scientist",
            "PhD required. 8 years of research experience.",
            "review",
        ),
        ("Junior Scientist", "5 years of industry experience preferred.", "yes"),
        (
            "Senior Research Scientist",
            "PhD research counts. 5 years post-degree experience required.",
            "no",
        ),
    ],
)
def test_stage(title: str, body: str, state: str) -> None:
    assert (
        seniority(replace(BASE, title=title, description=body), P, POLICY).state
        == state
    )


def test_research_is_not_industry() -> None:
    policy = Policy(research_years=6)
    assert (
        seniority(
            replace(BASE, description="5 years of research experience"), P, policy
        ).state
        == "yes"
    )
    assert (
        seniority(
            replace(BASE, description="5 years of industry experience"), P, policy
        ).state
        == "no"
    )


def test_priorities_and_audit() -> None:
    rows = []
    for job in (
        BASE,
        replace(BASE, job_id="two", location="Germany"),
        replace(
            BASE,
            job_id="three",
            title="Lead Research Scientist",
            description=f"{BASE.description} Manage a team of engineers.",
        ),
    ):
        fit = technical(job, P, Search())
        priority = prioritize(job, fit, P, Constraints(), POLICY)
        rows.append(Opportunity(job, evaluate(job, Search()), fit, priority))
    us, foreign, lead = rows
    assert us.fit.score == foreign.fit.score == lead.fit.score
    assert us.fit.score and us.fit.score > 70
    assert us.priority.value
    assert foreign.priority.value == pytest.approx(us.priority.value * 0.1, abs=0.01)
    assert lead.priority.value == pytest.approx(us.priority.value * 0.15, abs=0.01)
    assert select(rows, "application", POLICY) == [us]
    assert len(select(rows, "audit", POLICY)) == 3
    assert len(select(rows, "unsuitable", POLICY)) == 2
    assert select(rows, "application", replace(POLICY, minimum_priority=100)) == []


def test_separate_authorization() -> None:
    rules = Constraints(needs_sponsorship=True, locations=("Germany",))
    fit = technical(BASE, P, Search(constraints=rules))
    assert fit == technical(BASE, P, Search())
    assert prioritize(BASE, fit, P, rules, POLICY).authorization.status == "UNKNOWN"
    job = replace(
        BASE, description=f"{BASE.description} We do not offer visa sponsorship."
    )
    assert technical(job, P, Search()) == fit
    assert prioritize(job, fit, P, rules, POLICY).value == 0


@pytest.mark.parametrize(
    "phrase",
    [
        "Python, C++, or Rust",
        "PyTorch/JAX",
        "Experience in programming (Python, R, Matlab, C++)",
    ],
)
def test_choices(phrase: str) -> None:
    fit = technical(replace(BASE, description=phrase), P, Search())
    assert not fit.components["skills"].gaps


def test_context_and_depth() -> None:
    body = "You excel at ML. Our work combines optimization and physics. Use electrical transformers. https://x.org/reporting"
    assert all(
        term not in technical_text(body)
        for term in ("excel", "optimization", "transformers", "reporting")
    )
    assert "Excel" in technical_text("Microsoft Excel, Python")
    specialty = technical(
        replace(BASE, title="Research Scientist in Optics"), P, Search()
    )
    assert any("optics" in x for x in specialty.components["experience"].gaps)
    sparse = technical(
        replace(BASE, title="Research Engineer", description="Research."), P, Search()
    )
    assert sparse.score is not None and sparse.score < 70


def test_options(tmp_path: Path) -> None:
    assert load_policy(ROOT / "examples/priority.example.toml") == POLICY
    path = tmp_path / "options.toml"
    for value in ("international=2", "research_years=true", "other=0"):
        path.write_text("[priority]\n" + value)
        with pytest.raises(ValueError):
            load_policy(path)


def test_views_cli(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    boards = tmp_path / "boards.toml"
    boards.write_text(
        '[[companies]]\nname="Example"\nprovider="lever"\nboard_id="example"'
    )
    results = FetchResult(
        (BASE, replace(BASE, company="Overseas", job_id="2", location="Munich")),
        "complete",
        2,
        0,
    )
    with patch.dict("job_scout.__main__.PROVIDERS", {"lever": lambda *_: results}):
        for view in ("technical", "application", "audit", "unsuitable"):
            assert (
                main(
                    [
                        "--config",
                        str(boards),
                        "--profile",
                        str(PROFILE),
                        "--view",
                        view,
                        "--details",
                    ]
                )
                == 0
            )
            out = capsys.readouterr().out
            assert ("Overseas" in out) == (view != "application")
            assert "fit-v2" in out and "authorization:" in out


def test_comparison(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    search = tmp_path / "search.toml"
    search.write_text("[search]")
    compare(ROOT / "evaluation/synthetic-v1.csv", PROFILE, search, POLICY)
    out = capsys.readouterr().out
    assert (
        "fit-v2 Precision" in out
        and "fit-v1 Precision" in out
        and "yes above no 0 of 0" in out
    )
