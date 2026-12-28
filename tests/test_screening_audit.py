from argparse import Namespace
from dataclasses import replace
from pathlib import Path

import screening_audit as audit
from gmail_alerts import Alert


def screen(title: str) -> audit.Row:
    root = Path(__file__).resolve().parents[1] / "examples"
    s = audit.load_settings(
        Namespace(
            profile=root / "profile.example.toml",
            search=root / "search.example.toml",
            priority=None,
        )
    )
    s = replace(s, search=replace(s.search, exclude_titles=("manager",)))
    card = Alert(
        "", "", "local", "https://example.org/jobs/1", title, "Example", "Chicago, IL"
    )
    variants = [s, audit.expand(s, False), audit.expand(s, True)]
    row = audit.replay(card, variants)
    assert audit.lr.preliminary(card, s) == (
        None if row["A"] == "Excluded" else row["A"]
    )
    return row


def test_gap_and_hold():
    row = screen("Applied Researcher")
    assert row["reasons"] == (audit.GAP,)
    assert row["B"] in ("Priority", "Review")
    assert row["D"] == "Evidence required"


def test_independent_block():
    row = screen("Data Strategist Manager")
    assert "excluded title phrase matched" in row["reasons"]
    assert row["independent"]
    assert all(row[key] == "Excluded" for key in "ABCD")


def test_original_recognition_and_negative():
    for title in ("Research Engineer", "Applied Scientist", "Account Executive"):
        row = screen(title)
        assert len({row[key] for key in "ABCD"}) == 1
        assert (row["A"] == "Excluded") == (title == "Account Executive")


def test_blind_review():
    row = {
        "identity": "x",
        "title": "Applied Researcher",
        "employer": "Example",
        "location": "",
        "employment": "",
        "compensation": "",
        "snippet": "",
        "assessment": "private",
    }
    sample = audit.sample([row])
    assert (
        len(sample) == 1
        and "assessment" not in sample[0]
        and "identity" not in sample[0]
    )
