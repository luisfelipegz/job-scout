"""Fit-v3 regressions using fictional postings and profiles."""

from collections import Counter
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import pytest

from job_scout.__main__ import main
from job_scout.diagnostics import measure
from job_scout.eligibility import Status
from job_scout.filtering import evaluate
from job_scout.models import FetchResult, JobPosting
from job_scout.preferences import Constraints, Search
from job_scout.priority import Policy
from job_scout.profile import load_profile
from job_scout.refinement import career_stage, critical_gaps, refine, refined_fit
from job_scout.technical import technical
from job_scout.views import Opportunity, select

PATH = Path(__file__).parents[1] / "examples/profile.example.toml"
P = load_profile(PATH)
S = Search(constraints=Constraints(needs_sponsorship=True))
POL = Policy()
BODY = "PhD. Research in machine learning, optimization, data analysis. Python, SQL, NumPy and PyTorch. "
JOB = JobPosting(
    "lever",
    "example",
    "1",
    "Example",
    "Research Scientist",
    "https://example.org",
    "Boston, MA",
    BODY,
)


def result(text: str = "", job: JobPosting = JOB) -> Opportunity:
    job = replace(job, description=BODY + text)
    return refine(job, evaluate(job, S), refined_fit(job, P, S), P, S, POL)


@pytest.mark.parametrize(
    "term",
    [
        "computational chemistry",
        "molecular dynamics",
        "hardware fundamentals",
        "photonic device design",
        "electronic device design",
        "production software engineering",
        "GPU programming",
        "quantum error correction",
        "DFT",
        "electronic-structure theory",
        "coarse-grained MD",
        "small molecule drug discovery",
        "thin film deposition",
        "continuum mechanics",
    ],
)
def test_mandatory_specialty(term: str) -> None:
    row = result(f"Must have expertise in {term}.")
    assert row.queue == "audit" and "unverified" in row.reason
    assert row.priority.value is not None and row.priority.value < 20
    enriched = replace(P, experience=(*P.experience, term.lower()))
    assert not critical_gaps(row.job, enriched)


@pytest.mark.parametrize(
    "body",
    [
        "Molecular dynamics experience preferred.",
        "No prior experience in molecular dynamics required.",
        "Experience with molecular dynamics or machine learning.",
        "Our team researches computational chemistry.",
        "Experience in physics. Photonic device design is optional.",
        "Experience in molecular dynamics is not required.",
        "We welcome applicants interested in hardware design.",
    ],
)
def test_no_field_ban(body: str) -> None:
    assert not critical_gaps(
        replace(JOB, title="Computational Chemistry Scientist", description=body), P
    )


def test_discount_applied_once() -> None:
    row = result("DFT required. Expertise in molecular dynamics.")
    old = technical(row.job, P, S)
    assert old.score is not None and row.fit.score == pytest.approx(
        0.6 * old.score, abs=0.01
    )
    assert row.fit.version == "fit-v3" and old.version == "fit-v2"


@pytest.mark.parametrize(
    ("body", "state"),
    [
        ("8+ years of experience as a Data Scientist.", "no"),
        (
            "1 year industry experience (post Masters or PhD) in a commercial role.",
            "no",
        ),
        ("2+ years professional experience building quantitative trading tools.", "no"),
        ("5 years of post-PhD experience required.", "no"),
        ("PhD research counts. Five years of industry experience required.", "no"),
        ("PhD research counts. Manage a team of engineers.", "no"),
        ("PhD required. Own the technical strategy.", "no"),
        ("Proven track record of profitable trading.", "no"),
        ("Proven track record of commercial research.", "no"),
        ("Proven track record of publications.", "review"),
        ("Equivalent academic research accepted.", "yes"),
        ("PhD or equivalent research experience.", "yes"),
        ("PhD research counts.", "yes"),
        ("5 years of experience or a PhD.", "yes"),
        ("2+ years of relevant industry or research experience.", "review"),
        ("2+ years of academic or industry research experience.", "review"),
        ("3 years of experience in research.", "review"),
        ("5 years of industry experience preferred.", "review"),
        ("Technical leadership preferred.", "review"),
    ],
)
def test_experience_paths(body: str, state: str) -> None:
    assert (
        career_stage(
            replace(JOB, title="Senior Research Scientist", description=body), P, POL
        ).state
        == state
    )


def test_verified_research_years() -> None:
    job = replace(JOB, description="4 years of industry or research experience.")
    assert career_stage(job, P, replace(POL, research_years=4)).state == "yes"


@pytest.mark.parametrize(
    "text",
    [
        "Sponsorship: Yes",
        "Visa sponsorship: Yes, we sponsor visas.",
        "Yes, we sponsor visas and will assist.",
        "We offer visa sponsorship.",
        "",
    ],
)
def test_sponsorship_is_not_authorization(text: str) -> None:
    row = result(text)
    assert row.priority.authorization.status == Status.UNKNOWN
    assert (
        row.priority.authorization.checks[-1].reason
        == "Individual authorization unverified"
    )
    assert row.queue == "priority"


def test_distinct_queues() -> None:
    strong = result()
    uncertain = result("2+ years of research experience.")
    foreign = result(job=replace(JOB, location="Munich"))
    blocked = result("We do not offer visa sponsorship.")
    advanced = result("8 years of experience as a Data Scientist.")
    rows = [strong, uncertain, foreign, blocked, advanced]
    assert len({r.fit.score for r in rows}) == 1
    assert select(rows, "priority", POL) == [strong]
    assert select(rows, "review", POL) == [uncertain]
    assert select(rows, "audit", POL) == rows
    assert blocked.priority.authorization.status == Status.INELIGIBLE
    assert all(r.queue == "audit" for r in rows[2:])


def test_diagnostic_missing_judgments() -> None:
    assert measure(Counter({"unsure": 4}), 0) == "precision N/A, recall N/A"
    assert (
        measure(Counter({"yes": 2, "no": 2, "unsure": 1}), 8)
        == "precision 50.0%, recall 25.0%"
    )


@pytest.mark.parametrize("view", ["priority", "review", "audit", "technical"])
def test_cli(tmp_path: Path, capsys: pytest.CaptureFixture[str], view: str) -> None:
    boards = tmp_path / "config.toml"
    boards.write_text(
        '[[companies]]\nname="Example"\nprovider="lever"\nboard_id="example"'
    )
    batch = FetchResult(
        (
            JOB,
            replace(
                JOB,
                job_id="2",
                company="Unsure",
                description=BODY + "3 years of research experience.",
            ),
        ),
        "complete",
        2,
        0,
    )
    with patch.dict("job_scout.__main__.PROVIDERS", {"lever": lambda *_: batch}):
        args = [
            "--view",
            view,
            "--details",
            "--config",
            str(boards),
            "--profile",
            str(PATH),
        ]
        if view in ("audit", "technical"):
            args.append("--v3")
        assert main(args) == 0
    out = capsys.readouterr().out
    assert "fit-v3" in out
    assert ("Unsure" in out) == (view != "priority")


@pytest.mark.parametrize(
    ("description", "expected"),
    [
        ("Graduating between December 2028 and August 2029.", "audit"),
        ("Graduation date: 2028 or earlier.", "priority"),
        ("Graduating between Sep. 2028 – Jul. 2029.", "audit"),
        ("Graduating between December 2023 and August 2024.", "review"),
        (
            "Requirements: Currently pursuing a Bachelor’s or Ph.D. with expected graduation by Summer 2029.",
            "audit",
        ),
        ("What you'll need to succeed Pursuing a graduate degree (MSc, PhD).", "audit"),
        ("Currently enrolled in an MS or PhD program.", "audit"),
        ("Requirements: Must return to school after the program.", "audit"),
        ("Graduate studies preferred. Degree completed by 2029.", "priority"),
        ("Mentor students pursuing a graduate degree.", "priority"),
        (
            "Currently pursuing a degree in science or recent graduates welcome.",
            "priority",
        ),
        (
            "Degree completed to start full time in February or August 2029, or currently in a postdoctoral position.",
            "review",
        ),
    ],
)
def test_cohort_rules(description: str, expected: str) -> None:
    job = replace(JOB, description=BODY + description)
    search = replace(S, exclude_student_only=True)
    fit = refined_fit(job, P, search)
    row = refine(
        job, evaluate(job, search), fit, P, search, replace(POL, graduation_year=2024)
    )
    assert row.queue == expected
    assert row.fit == fit
    assert row.priority.authorization.status == Status.UNKNOWN


def test_missing_cohort_facts() -> None:
    assert result("Graduating between December 2028 and July 2029.").queue == "review"
    assert result("Currently pursuing a graduate degree.").queue == "review"


def test_senior_research_scope() -> None:
    job = replace(JOB, title="ML Research Scientist (Senior / Staff / Principal)")
    assert (
        result(
            "Lead critical research initiatives. Mentor and guide other researchers.",
            job,
        ).queue
        == "audit"
    )
    assert (
        result("PhD research qualifies. Mentor other researchers.", job).queue
        != "audit"
    )
    assert (
        result("Lead critical research initiatives. Mentoring optional.", job).queue
        != "audit"
    )
    assert result("Doctoral research qualifies.", job).queue == "priority"
