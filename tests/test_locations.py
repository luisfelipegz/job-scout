"""Fictional geography preferences and offline evidence checks."""

from dataclasses import replace
from pathlib import Path

import pytest

from job_scout.models import JobPosting
from job_scout.preferences import Search
from job_scout.priority import Policy, geography, load_policy, local_policy
from job_scout.profile import load_profile
from job_scout.refinement import refined_fit

CONFIG = """[priority]
international=0.10
[geography]
preferred_factor=1.0
other_factor=0.70
less_factor=0.50
remote_factor=1.0
[geography.preferred]
IL=["Chicago","Evanston","Naperville"]
CA=["San Francisco", "SF Bay Area","Palo Alto","Pasadena","San Mateo","Foster City","Santa Clara"]
NJ=["Jersey City","Hoboken"]
FL=["Miami","Fort Lauderdale","Boca Raton"]
NY=["NYC","New York","New York City"]
[geography.less_preferred]
TX=["Austin","Round Rock"]
"""
JOB = JobPosting(
    "lever", "lab", "1", "Lab", "Research Scientist", "https://example.org/1"
)


@pytest.fixture
def policy(tmp_path: Path) -> Policy:
    path = tmp_path / "policy.toml"
    path.write_text(CONFIG)
    return load_policy(path)


@pytest.mark.parametrize(
    "location",
    [
        "Jersey City, NJ",
        "Hoboken, New Jersey",
        "Evanston, IL",
        "Naperville, Illinois",
        "Pasadena, CA",
        "Foster City, CA",
        "San Mateo, CA USA",
        "California, Santa Clara",
        "Palo Alto, California",
        "Boca Raton, FL",
        "Fort Lauderdale, FL",
        "NYC or SF Bay Area",
        "Chicago, New York",
        "London & San Francisco",
        "Austin, TX; Chicago, IL",
        "Boston, MA; San Francisco, CA (Hybrid)",
    ],
)
def test_preferred(policy: Policy, location: str) -> None:
    g = geography(replace(JOB, location=location), policy)
    assert g.state == "yes" and g.factor == 1


@pytest.mark.parametrize(
    ("location", "factor"),
    [
        ("Austin", 0.5),
        ("Austin, TX", 0.5),
        ("Round Rock, Texas", 0.5),
        ("Austin, MN", 0.7),
        ("Pasadena, TX", 0.7),
        ("Boston, MA", 0.7),
        ("USA", 0.7),
        ("Boulder, CO or Austin, TX", 0.7),
        ("Tel Aviv, IL", 0.1),
        ("Toronto, CA", 0.1),
        ("Bangalore, IN", 0.1),
        ("Berlin, DE", 0.1),
        ("Hong Kong", 0.1),
        ("San José, Costa Rica", 0.1),
        ("IL", 0.4),
        ("CA", 0.4),
        ("IN", 0.4),
        ("Portland", 0.4),
        ("", 0.4),
    ],
)
def test_other_locations(policy: Policy, location: str, factor: float) -> None:
    g = geography(replace(JOB, location=location), policy)
    assert g.factor == factor
    assert g.state == {0.1: "no", 0.4: "review"}.get(factor, "yes")


@pytest.mark.parametrize(
    ("loc", "body", "state"),
    [
        ("Remote - US", "Benefits for folks outside the US vary.", "yes"),
        ("United States", "Remote role, based in the Eastern US Time Zone.", "review"),
        ("Remote - US", "You must reside in California or Nevada.", "review"),
        ("Remote - US", "Eligible states: NY, NJ.", "review"),
        ("Remote - US", "We cannot hire residents of Texas.", "review"),
        ("Remote - US", "We only hire in California.", "review"),
        ("Remote - US", "US applicants only. We have offices in Seattle.", "yes"),
        ("Remote - US", "Must be based in Canada.", "review"),
        ("Remote - US", "Remote work is not permitted.", "review"),
        ("Remote - US (CA only)", "", "review"),
        ("Remote - Canada", "", "no"),
        ("Remote", "Work remotely from the United States.", "yes"),
        ("Remote", "Must be authorized to work in the United States.", "review"),
        ("Remote", "Work from anywhere within the U.S.", "yes"),
        ("Remote", "We are based in the United States.", "review"),
        ("Remote", "You cannot work from the US.", "no"),
        ("Remote - US hours", "", "review"),
        ("Remote", "Work from anywhere.", "review"),
        ("San Francisco", "", "review"),
    ],
)
def test_remote(policy: Policy, loc: str, body: str, state: str) -> None:
    g = geography(
        replace(JOB, location=loc, description=body, workplace_type="remote"), policy
    )
    assert g.state == state
    if state == "yes":
        assert g.factor == 1


def test_policy_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    Path("private").mkdir()
    profile = Path("private/profile.toml")
    assert local_policy(None, profile) == Policy()
    profile.with_name("priority.toml").write_text(CONFIG)
    assert (
        geography(replace(JOB, location="Austin"), local_policy(None, profile)).factor
        == 0.5
    )
    override = tmp_path / "other.toml"
    override.write_text(CONFIG.replace("less_factor=0.50", "less_factor=0.25"))
    assert (
        geography(
            replace(JOB, location="Austin"), local_policy(override, profile)
        ).factor
        == 0.25
    )
    assert local_policy(None, Path("examples/profile.example.toml")) == Policy()


def test_no_technical_penalty(policy: Policy) -> None:
    profile = load_profile(Path(__file__).parents[1] / "examples/profile.example.toml")
    jobs = [
        replace(
            JOB,
            location=loc,
            description="Research with Python, SQL and machine learning.",
        )
        for loc in ("Austin", "San Francisco", "Boston, MA", "London", "Remote")
    ]
    assert len({refined_fit(j, profile, Search()).score for j in jobs}) == 1
    assert len({geography(j, policy).factor for j in jobs}) == 5


@pytest.mark.parametrize(
    "bad",
    [
        "other_factor=1.1",
        "remote_factor=true",
        "unknown=1",
        'preferred.XX=["Example"]',
        'preferred.CA=["City"]\nless_preferred.CA=["City"]',
    ],
)
def test_policy_validation(tmp_path: Path, bad: str) -> None:
    path = tmp_path / "bad.toml"
    path.write_text("[priority]\n[geography]\n" + bad)
    with pytest.raises(ValueError):
        load_policy(path)


@pytest.mark.parametrize("location", ["United States", "USA", "U.S."])
def test_us_without_metro(location: str, policy: Policy) -> None:
    geo = geography(
        replace(
            JOB,
            location=location,
            workplace_type="hybrid",
            description="Our offices include San Francisco.",
        ),
        policy,
    )
    assert geo.state == "yes" and geo.factor == 0.70
    assert "metro unspecified" in geo.reason
