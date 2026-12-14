"""Scoring and end-to-end CLI contracts without live network requests."""

from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest

from job_scout.__main__ import main
from job_scout.classification import classify
from job_scout.config import ConfigError
from job_scout.eligibility import Status
from job_scout.filtering import evaluate
from job_scout.models import JobPosting
from job_scout.preferences import Constraints, Search
from job_scout.profile import load_profile
from job_scout.ranking import Fit, order, score

ROOT = Path(__file__).parents[1]
PROFILE = ROOT / "examples/profile.example.toml"
P = load_profile(PROFILE)


def posting(
    body: str | None, title: str = "Data Scientist", key: str = "1"
) -> JobPosting:
    return JobPosting(
        "lever",
        "test",
        key,
        "Fictional",
        title,
        "https://example.org",
        description=body,
    )


def fit(job: JobPosting) -> Fit:
    return score(job, classify(job, Search()), P)


def test_weighted_fit() -> None:
    result = fit(
        posting("Python and Rust required. Forecasting. Master's degree preferred.")
    )
    assert result.score == 65
    assert result.coverage == 1
    assert result.contributions == {
        "skills": 20,
        "role": 25,
        "experience": 20,
        "qualifications": 0,
    }
    assert "required" in result.components["skills"].gaps[0]
    assert "preferred" in result.components["qualifications"].gaps[0]
    assert "python" in result.summary() and "fit-v1" == result.version


def test_experience_mismatch() -> None:
    good = fit(posting("Python. Forecasting."))
    bad = fit(posting("Python. Embedded systems."))
    assert good.components["experience"].score == 100
    assert bad.components["experience"].score == 0
    assert good.score is not None and bad.score is not None and good.score > bad.score


def test_proficiency() -> None:
    result = fit(posting("Advanced SQL required. Python preferred."))
    assert result.components["skills"].score == 50
    assert "working" in result.components["skills"].gaps[0]


def test_unknown_qualification_and_sparse() -> None:
    partial = fit(posting("Python and SQL. PhD required."))
    assert partial.coverage == 0.65
    assert partial.components["qualifications"].score is None
    assert "required" in partial.components["qualifications"].unknown[0]
    assert fit(posting("Ph.D. preferred.")).components["qualifications"].score == 100
    assert fit(posting(None, "Coordinator")).score is None
    assert fit(posting("Python Python Python", "Coordinator")).score is None
    assert fit(posting("SQL and Java.")) == fit(posting("SQL SQL SQL and Java."))


def test_weight_override() -> None:
    p = replace(
        P, weights={"skills": 1, "experience": 0, "role": 0, "qualifications": 0}
    )
    assert score(posting("SQL and Java."), {}, p).score == 50
    assert score(posting("Forecasting."), {}, p).score is None


@pytest.mark.parametrize(
    "text",
    [
        "",
        "[weights]\nrole=-1",
        "[weights]\nrole=nan",
        "[weights]\nskills=0\nexperience=0\nrole=0\nqualifications=0",
        "[skills]\npython='invalid'",
        "[eligibility]\nexperience_years=true",
        "[ranking]\nminimum_score=101",
        "[preferences]\ncategories=['unknown']",
    ],
)
def test_bad_profile(tmp_path: Path, text: str) -> None:
    path = tmp_path / "profile.toml"
    path.write_text(
        text
        if text.startswith("[skills]") or not text
        else "[skills]\npython='working'\n" + text
    )
    with pytest.raises(ConfigError):
        load_profile(path)


def test_eligibility_separation() -> None:
    search = Search(constraints=Constraints(needs_sponsorship=True))
    original = posting("Python and SQL required.")
    for suffix, state in [
        ("", Status.UNKNOWN),
        (" We offer visa sponsorship.", Status.ELIGIBLE),
        (" Visa sponsorship is not available.", Status.INELIGIBLE),
    ]:
        job = replace(original, description=(original.description or "") + suffix)
        assert evaluate(job, search).eligibility.status == state
        assert fit(job) == fit(original)
    p = replace(P, experience_years=1, seniority=("junior",))
    senior = posting(
        "5+ years of experience required. Python.", "Senior Data Scientist"
    )
    assert evaluate(senior, p.search(search)).eligibility.status == Status.INELIGIBLE
    assert score(senior, classify(senior, search), p) == fit(senior)


def test_order() -> None:
    jobs = [
        posting(None, "Other", "0"),
        posting("SQL Java", key="z"),
        posting("SQL Java", key="a"),
        posting("SQL", key="d"),
    ]
    assert [j.job_id for j in sorted(jobs, key=lambda j: order(j, fit(j)))] == [
        "d",
        "a",
        "z",
        "0",
    ]


@pytest.mark.parametrize(
    "term",
    [
        "optimization",
        "statistical simulation",
        "model evaluation",
        "computational research",
        "scientific computing",
    ],
)
def test_borderline(term: str) -> None:
    job = posting(f"Work on {term}.", "Developer")
    search = Search(categories=("research_engineering",))
    assert evaluate(job, search).exclusions
    decision = evaluate(job, search, borderline=True)
    assert not decision.exclusions and "borderline" in decision.notes[0]
    assert evaluate(
        job, replace(search, exclude_titles=("developer",)), borderline=True
    ).exclusions
    denied = replace(job, description=f"{term}. Visa sponsorship is not available.")
    assert evaluate(
        denied,
        replace(search, constraints=Constraints(needs_sponsorship=True)),
        borderline=True,
    ).exclusions


def test_cli_global_order(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    boards = tmp_path / "boards.toml"
    boards.write_text(
        "".join(
            f'[[companies]]\nname="{name}"\nprovider="lever"\nboard_id="{name}"\n'
            for name in ("A", "B")
        )
    )
    profile = tmp_path / "profile.toml"
    profile.write_text(
        PROFILE.read_text().replace("minimum_score = 0", "minimum_score = 20")
    )

    def data(name: str, body: str) -> dict[str, str]:
        return {
            "id": name,
            "text": name,
            "hostedUrl": "https://example.org",
            "descriptionPlain": body,
        }

    responses = [
        httpx.Response(
            200,
            json=[
                data("Data Scientist", "Java. Rust."),
                data("Untitled", ""),
                data("Analyst", "Rust required."),
            ],
        ),
        httpx.Response(200, json=[data("ML Engineer", "Python.")]),
    ]
    with patch("time.sleep"), patch.object(httpx.Client, "get", side_effect=responses):
        assert (
            main(["--profile", str(profile), "--config", str(boards), "--details"]) == 0
        )
    out = capsys.readouterr().out
    assert (
        out.index("ML Engineer") < out.index("Data Scientist") < out.index("Untitled")
    )
    assert "Analyst" not in out and "unscored" in out and "potential gap" in out
    assert "retained 3 | filtered out 1" in out


def test_ambiguous_signals() -> None:
    assert (
        fit(posting("R&D team. Go-to-market planning.")).components["skills"].score
        is None
    )
    assert fit(posting("Optimization optimization.", "Specialist")).score is None
    decision = evaluate(
        posting("Focus on sales optimization.", "Marketing Manager"),
        Search(categories=("data_science",)),
        borderline=True,
    )
    assert decision.exclusions


def test_unlisted_required_degree() -> None:
    part = fit(posting("Master's degree required.")).components["qualifications"]
    assert "not verified" in part.unknown[0] and part.score is None


def test_config_error_precedes_network(tmp_path: Path) -> None:
    path = tmp_path / "profile.toml"
    path.write_text("[weights]\nrole=-1")
    with patch("httpx.Client") as client, pytest.raises(SystemExit) as exc:
        main(
            [
                "--config",
                str(ROOT / "examples/config.example.toml"),
                "--profile",
                str(path),
            ]
        )
    assert exc.value.code == 2
    client.assert_not_called()


def test_unknown_never_becomes_lower_score(capsys: pytest.CaptureFixture[str]) -> None:
    from job_scout.__main__ import show_ranked

    search = Search(constraints=Constraints(needs_sponsorship=True))
    a = posting("Python. SQL.", key="2")
    b = posting("Java. Rust. We offer visa sponsorship.", key="1")
    rows = [(j, evaluate(j, search), fit(j)) for j in (a, b)]
    show_ranked(rows, False)
    output = capsys.readouterr().out
    assert output.index("ELIGIBLE") < output.index("UNKNOWN")
    assert fit(a).score == 100 and fit(b).score is not None
