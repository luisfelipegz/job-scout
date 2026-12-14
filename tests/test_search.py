"""Offline examples for search decisions and the command-line audit view."""

from pathlib import Path
from unittest.mock import patch

import httpx
import pytest

from job_scout.__main__ import main
from job_scout.classification import classify
from job_scout.config import ConfigError
from job_scout.eligibility import Status, assess
from job_scout.filtering import evaluate
from job_scout.models import JobPosting
from job_scout.preferences import Constraints, Search, load_search


def job(
    title: str = "Research Engineer",
    body: str | None = None,
    location: str | None = None,
    mode: str | None = None,
) -> JobPosting:
    return JobPosting(
        "lever",
        "demo",
        "id",
        "Example",
        title,
        "https://example.org",
        description=body,
        location=location,
        workplace_type=mode,
    )


@pytest.mark.parametrize(
    "title,category",
    [
        ("Quantitative Researcher", "quantitative_research"),
        ("Machine Learning Engineer", "machine_learning"),
        ("AI Engineer", "machine_learning"),
        ("Data Scientist", "data_science"),
        ("Scientific Computing Engineer", "research_engineering"),
        ("Research Engineer", "research_engineering"),
    ],
)
def test_titles(title: str, category: str) -> None:
    assert "title" in classify(job(title), Search())[category]


@pytest.mark.parametrize(
    "title",
    [
        "Account Executive, AI",
        "Research Coordinator",
        "Sales Engineer - Machine Learning",
        "Data Entry",
        "ML",
        "AI",
        "Recruiter - Data Science",
    ],
)
def test_ambiguous(title: str) -> None:
    assert not classify(
        job(title, "Work with our research, AI and data science teams."), Search()
    )


def test_multilabel() -> None:
    result = classify(
        job(
            "Research Engineer, Perception",
            "Develop machine learning systems with PyTorch",
        ),
        Search(),
    )
    assert "description" in result["machine_learning"]
    assert "title" in result["research_engineering"]


def test_synonyms() -> None:
    settings = load_search(Path(__file__).parents[1] / "examples/search.example.toml")
    assert "research_engineering" in classify(
        job("Simulation Research Developer"), settings
    )


@pytest.mark.parametrize(
    "body,status",
    [
        (None, "UNKNOWN"),
        ("Great benefits.", "UNKNOWN"),
        ("Visa sponsorship may be available.", "UNKNOWN"),
        ("We offer visa sponsorship only for some applicants.", "UNKNOWN"),
        ("We offer visa sponsorship.", "ELIGIBLE"),
        ("Visa sponsorship is available.", "ELIGIBLE"),
        ("We do not offer visa sponsorship.", "INELIGIBLE"),
        ("We cannot sponsor visas.", "INELIGIBLE"),
        ("Visa sponsorship is not available.", "INELIGIBLE"),
        ("Visa sponsorship available. We cannot sponsor visas.", "UNKNOWN"),
        ("Candidates must be authorized to work without sponsorship.", "INELIGIBLE"),
        ("No visa sponsorship required.", "UNKNOWN"),
    ],
)
def test_sponsorship(body: str | None, status: str) -> None:
    decision = evaluate(
        job(body=body), Search(constraints=Constraints(needs_sponsorship=True))
    )
    assert decision.eligibility.status == status
    assert bool(decision.exclusions) == (status == "INELIGIBLE")


def test_unknown_visible() -> None:
    assert assess(job(), Constraints()).status == Status.UNKNOWN
    assert not evaluate(job(), Search()).exclusions
    assert evaluate(job(), Search(exclude_unknown=True)).exclusions


def test_authorization() -> None:
    posting = job(body="Applicants must be legally authorized to work in Canada.")
    assert (
        assess(posting, Constraints(has_work_authorization=True)).status
        == Status.ELIGIBLE
    )
    result = assess(
        posting, Constraints(has_work_authorization=False, needs_sponsorship=True)
    )
    assert (
        result.status == Status.INELIGIBLE and result.checks[0].status == Status.UNKNOWN
    )
    assert (
        assess(job(location="Canada"), Constraints(has_work_authorization=True)).status
        == Status.UNKNOWN
    )


@pytest.mark.parametrize(
    "body,state",
    [
        ("5+ years of experience", "INELIGIBLE"),
        ("At least 3 years of relevant experience", "ELIGIBLE"),
        ("7+ years of experience preferred", "UNKNOWN"),
        ("2+ years of experience or 5+ years of experience", "UNKNOWN"),
        ("3+ years of experience. 6+ years of experience.", "UNKNOWN"),
        (None, "UNKNOWN"),
    ],
)
def test_experience(body: str | None, state: str) -> None:
    assert assess(job(body=body), Constraints(experience_years=3)).status == state


def test_seniority_and_location() -> None:
    rules = Constraints(
        locations=("boston",), workplaces=("hybrid",), seniority=("senior",)
    )
    assert (
        assess(
            job("Senior Data Scientist", location="Boston, MA", mode="hybrid"), rules
        ).status
        == Status.ELIGIBLE
    )
    assert assess(job("Junior Engineer"), rules).status == Status.INELIGIBLE
    assert assess(job(location="Chicago"), rules).status == Status.INELIGIBLE
    assert (
        assess(job("Junior / Senior Engineer", location="Boston"), rules).status
        == Status.UNKNOWN
    )
    assert assess(job(mode="on-site"), rules).status == Status.INELIGIBLE


def test_filters() -> None:
    rules = Search(
        categories=("research_engineering",),
        include=("python", "ml"),
        exclude=("sales",),
    )
    assert not evaluate(job(), rules).exclusions
    assert not evaluate(job(body="Python and presales"), rules).exclusions
    assert evaluate(job(body="Python sales"), rules).exclusions
    assert evaluate(job(body="HTML"), rules).exclusions
    assert evaluate(job("Data Scientist", "Python"), rules).exclusions
    assert evaluate(job("Data Scientist", "Python"), rules).eligibility == assess(
        job(), Constraints()
    )


@pytest.mark.parametrize(
    "data",
    [
        "[search]\ncategories=['invalid']",
        "[eligibility]\nexperience_years=true",
        "[eligibility]\nneeds_sponsorship='yes'",
        "[synonyms]\nfoo=['test']",
        "[search]\nexclude_unknown=1",
        "[search]\ninclude=[' ']",
    ],
)
def test_bad_settings(tmp_path: Path, data: str) -> None:
    path = tmp_path / "prefs.toml"
    path.write_text(data)
    with pytest.raises(ConfigError):
        load_search(path)


def test_cli_search(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    boards = tmp_path / "companies.toml"
    boards.write_text('[company]\nname="Test"\nprovider="lever"\nboard_id="example"')
    prefs = tmp_path / "search.toml"
    prefs.write_text(
        '[search]\ncategories=["data_science"]\n[eligibility]\nneeds_sponsorship=true'
    )
    args = ["--config", str(boards), "--search", str(prefs)]
    rows = [
        {"id": str(i), "text": title, "hostedUrl": "https://example.org"}
        for i, title in enumerate(["Data Scientist", "Recruiter"])
    ]
    with patch.object(httpx.Client, "get", return_value=httpx.Response(200, json=rows)):
        assert main(args) == 0
        output = capsys.readouterr().out
        assert "REVIEW | UNKNOWN" in output and "Recruiter" not in output
        assert (
            "Retrieved 2 | retained 1 | filtered out 1 | eligibility review 1" in output
        )
        assert main([*args, "--all"]) == 0
        assert "no target category matched" in capsys.readouterr().out


def test_residence_evidence() -> None:
    rules = Constraints(locations=("chicago",))
    body = "Candidates must be based in Boston."
    assert assess(job(body=body, location="Remote"), rules).status == Status.INELIGIBLE
    assert assess(job(body=body, location="Chicago"), rules).status == Status.UNKNOWN
    assert assess(job(location="Remote"), rules).status == Status.UNKNOWN
    assert (
        assess(job(body="You must reside in Chicago."), rules).status == Status.ELIGIBLE
    )


def test_waiver_and_conflict() -> None:
    rules = Constraints(has_work_authorization=False)
    waiver = "No work authorization required."
    assert assess(job(body=waiver), rules).status == Status.ELIGIBLE
    assert (
        assess(job(body=waiver + " Work authorization required."), rules).status
        == Status.UNKNOWN
    )


def test_program_manager() -> None:
    assert not classify(
        job("Technical Program Manager - Artificial Intelligence"), Search()
    )


def test_extra_requirements() -> None:
    rules = Constraints(required_phrases=("flexible hours",))
    assert assess(job(), rules).status == Status.UNKNOWN
    assert (
        assess(job(body="Flexible hours available."), rules).status == Status.ELIGIBLE
    )


def test_workplace_ambiguity() -> None:
    rules = Constraints(workplaces=("remote",))
    assert assess(job(location="Remote"), rules).status == Status.ELIGIBLE
    assert assess(job(location="Remote", mode="hybrid"), rules).status == Status.UNKNOWN


def test_authorization_not_citizenship() -> None:
    posting = job(body="Work authorization required. U.S. citizenship required.")
    assert (
        assess(posting, Constraints(has_work_authorization=True)).status
        == Status.UNKNOWN
    )


def test_specialized_role() -> None:
    assert "data_science" in classify(job("Data Scientist, Marketing"), Search())
    assert "machine_learning" in classify(job("Research Engineer, AI"), Search())
    assert not classify(job("Developer", "Numerical simulation"), Search())


@pytest.mark.parametrize(
    "word",
    ["internal", "international", "internet", "internally", "internship", "interns"],
)
def test_intern_boundary(word: str) -> None:
    assert not evaluate(
        job(f"Data Scientist - {word}"), Search(exclude=("intern",))
    ).exclusions


@pytest.mark.parametrize(
    "body",
    [
        "Mentor an intern and interns.",
        "Bonus: internship or research experience.",
        "Coordinate with the manager.",
    ],
)
def test_legacy_role_filters(body: str) -> None:
    rules = Search(exclude=("intern", "interns", "manager", "internship"))
    assert not evaluate(job("Data Scientist", body), rules).exclusions


def test_title_scope(tmp_path: Path) -> None:
    path = tmp_path / "prefs.toml"
    path.write_text(
        '[search]\nexclude_titles=["intern","head of","manager","internship"]\nexclude_student_only=true'
    )
    rules = load_search(path)
    for title in (
        "Research INTERN, ML",
        "Head-of-Data Science",
        "Engineering Manager",
        "Data Science Internship",
        "Contract Student Worker - Data Scientist",
    ):
        assert evaluate(job(title), rules).exclusions
        assert not evaluate(job(title), Search()).exclusions
    assert not evaluate(
        job("Internal Tools Engineer", "Reports to head of engineering."), rules
    ).exclusions


@pytest.mark.parametrize(
    "body,skip",
    [
        ("Applicants must be currently enrolled in a degree program.", True),
        ("Open only to graduate students.", True),
        ("Mentor graduate students.", False),
        ("No student enrollment required.", False),
        ("Student enrollment is preferred.", False),
        ("Employees must be enrolled in benefits.", False),
    ],
)
def test_student_only(body: str, skip: bool) -> None:
    result = evaluate(job(body=body), Search(exclude_student_only=True))
    assert bool(result.exclusions) == skip
    assert result.eligibility.status == Status.UNKNOWN


@pytest.mark.parametrize(
    "body",
    [
        "Bonus qualifications: model evaluation. Our company works in machine learning.",
        "Fine tuning compute hardware. We work on machine learning.",
        "Support machine learning teams. PyTorch experience preferred.",
        "Build tools that check LLM output.",
        "We support workflows from data engineering to training our AI models.",
        "Partner with teams that train machine learning models.",
        "Familiarity with model training and machine learning is a plus.",
    ],
)
def test_incidental_ml(body: str) -> None:
    assert "machine_learning" not in classify(job("Software Engineer", body), Search())


@pytest.mark.parametrize(
    "body",
    [
        "Train and deploy machine learning models.",
        "You will develop neural networks.",
        "Fine-tune large language models.",
        "Build machine learning pipelines using PyTorch.",
    ],
)
def test_ml_work(body: str) -> None:
    reason = classify(job("Software Engineer", body), Search())["machine_learning"]
    assert reason.startswith("description:")


def test_hpc_title() -> None:
    result = classify(job("Senior/Staff Software Engineer, HPC"), Search())
    assert set(result) == {"research_engineering"}


def test_relevant_intern_filtered_independently() -> None:
    posting = job(
        "Software Engineer Intern",
        "Build and evaluate algorithms or machine learning models.",
    )
    decision = evaluate(posting, Search(exclude_titles=("intern",)))
    assert "machine_learning" in decision.categories
    assert decision.exclusions and decision.eligibility.status == Status.UNKNOWN
