"""Synthetic alerts only. No private configuration or historical judgments."""

import subprocess
import sys
from argparse import Namespace
from dataclasses import replace
from pathlib import Path

import pytest

from evidence_decision import Gate, Protection, Route, decide
from gmail_alerts import Alert
from job_scout.daily import Settings, load_settings
from job_scout.expansion.options import Access
from job_scout.locations import Geography
from lead_bank import Submissions
from lead_recovery import preliminary

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def settings() -> Settings:
    s = load_settings(
        Namespace(
            profile=ROOT / "examples/profile.example.toml",
            search=ROOT / "examples/search.example.toml",
            priority=None,
        )
    )
    return replace(
        s,
        search=replace(
            s.search,
            exclude_titles=("intern", "internship", "manager", "director"),
            exclude_institutional_postdocs=True,
        ),
        policy=replace(s.policy, geography=Geography({}, {}, 1, 0.8, 0.5, 0.7)),
        access=Access(citizen=False, clearance=False, opt=True),
    )


def alert(title: str, body: str = "", location: str = "Chicago, IL") -> Alert:
    return Alert(
        "",
        "",
        "example",
        "https://example.org/jobs/1",
        title,
        "Example LLC",
        location,
        body,
    )


@pytest.mark.parametrize(
    ("title", "route"),
    [
        ("Applied Scientist", Route.CONTINUE),
        ("Research Engineer", Route.CONTINUE),
        ("Applied Researcher", Route.HOLD),
        ("Research Staff, Voice AI", Route.HOLD),
        ("Research, Audio Expertise", Route.HOLD),
        ("Quantitative Research Intern", Route.HOLD),
        ("Data Analytics Developer Intern", Route.HOLD),
        ("Floor Trader - Graduate Program", Route.HOLD),
        ("PhD Program - Quantitative Finance", Route.HOLD),
        ("Systematic Portfolio Strategy", Route.HOLD),
        ("Data Engineer", Route.HOLD),
        ("Automation Engineer", Route.HOLD),
        ("Sales Automation Engineer", Route.EXCLUDE),
        ("Automation Coordinator", Route.EXCLUDE),
        ("Automation Engineering Manager", Route.EXCLUDE),
        ("Principal Researcher", Route.EXCLUDE),
        ("Data Engineer Lead", Route.EXCLUDE),
        ("Accounts Clerk", Route.EXCLUDE),
        ("Applied Researcher Director", Route.EXCLUDE),
        ("Research Staff Intern", Route.EXCLUDE),
        ("Applied Researcher Contract", Route.EXCLUDE),
    ],
)
def test_routes(settings: Settings, title: str, route: Route) -> None:
    c = alert(title)
    original = preliminary(c, settings)
    result = decide(c, settings)
    assert result.route == route
    assert result == decide(c, settings)
    assert result.group == original == preliminary(c, settings)
    if route == Route.HOLD:
        assert original is None and result.investigation_match and not result.hard
    if route == Route.CONTINUE:
        assert (
            result.first is None
            and result.group
            and (result.technical or result.screening.categories)
        )


@pytest.mark.parametrize(
    ("body", "gate"),
    [
        ("Must be currently enrolled in a university.", Gate.STUDENT),
        ("US citizenship required.", Gate.ACCESS),
        ("Active security clearance required.", Gate.ACCESS),
        ("5 years of management experience required.", Gate.LEVEL),
    ],
)
def test_independent_restrictions(settings: Settings, body: str, gate: Gate) -> None:
    c = alert("Quantitative Research Intern", body, "Shanghai, China")
    r = decide(c, settings)
    assert r.first == Gate.INTERNSHIP and Gate.FOREIGN in r.gates
    assert gate in r.hard and r.route == Route.EXCLUDE


def test_geography(settings: Settings) -> None:
    c = alert("Quant Researcher", location="Singapore, Singapore")
    r = decide(c, settings)
    assert r.route == Route.HOLD and r.gates == (Gate.FOREIGN,)
    assert r.geography.state == "no" and not r.hard
    assert (
        decide(replace(c, title="Junior Financial Analyst / Trader"), settings).route
        == Route.EXCLUDE
    )


@pytest.mark.parametrize(
    "company", ["Example University", "Example National Laboratory", "Example LLC"]
)
def test_appointment(settings: Settings, company: str) -> None:
    r = decide(
        replace(alert("Postdoctoral Research Scientist"), employer=company), settings
    )
    if company == "Example LLC":
        assert r.route == Route.CONTINUE
    else:
        assert Gate.APPOINTMENT in r.gates and r.route == Route.EXCLUDE


@pytest.mark.parametrize("guard", list(Protection))
def test_external_guards(settings: Settings, guard: Protection) -> None:
    for title in ("Research Scientist", "Applied Researcher"):
        c = alert(title)
        if guard == Protection.APPLICATION:
            assert Submissions(roles={("example", title.lower())}).matches(
                c.employer, c.title, set()
            )
        r = decide(c, settings, protections=(guard,))
        assert r.first == guard and r.group is None and r.route == Route.EXCLUDE


def test_unknown_and_conflict(settings: Settings) -> None:
    c = replace(alert("Applied Researcher"), employer="")
    r = decide(c, settings)
    assert "employer" in r.missing and "snippet" in r.missing
    assert r.authorization == "verify" and r.route == Route.HOLD
    invalid = decide(replace(c, conflict=True), settings)
    assert invalid.first == Gate.CONFLICT and Gate.CATEGORY in invalid.gates
    assert invalid.route == Route.EXCLUDE


def test_independent_import() -> None:
    subprocess.run(
        [
            sys.executable,
            "-B",
            "-c",
            "import sys, evidence_decision; assert not {'screening_calibration','screening_audit'} & sys.modules.keys()",
        ],
        cwd=ROOT,
        check=True,
    )


def test_verified_graduation_window(settings: Settings) -> None:
    c = alert("Quantitative Research Intern - Summer 2027")
    assert decide(c, settings).route == Route.HOLD
    blocked = decide(c, settings, protections=(Protection.GRADUATION,))
    assert blocked.hard == (Protection.GRADUATION,)
    assert blocked.reconsiderable == (Gate.INTERNSHIP,)
    assert blocked.route == Route.EXCLUDE


def test_independent_title_exclusion(settings: Settings) -> None:
    r = decide(alert("Data Analytics Developer Intern Manager"), settings)
    assert Gate.TITLE in r.gates and Gate.CATEGORY in r.gates
    assert r.route == Route.EXCLUDE
    assert (
        decide(alert("Applied Researcher", "No direct reports."), settings).route
        == Route.HOLD
    )


def test_unrecognized_exclusion_stays_blocked(settings: Settings) -> None:
    s = replace(settings, search=replace(settings.search, exclude=("automation",)))
    r = decide(alert("Automation Engineer"), s)
    assert Gate.OTHER in r.gates and r.route == Route.EXCLUDE
