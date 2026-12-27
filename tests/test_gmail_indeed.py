"""Synthetic heading-based Indeed digests."""

import base64
import sqlite3
from contextlib import closing
from unittest.mock import patch

import pytest

from gmail_alerts import PARSER, Alert, extract
from gmail_diagnostics import inspect
from gmail_discovery import Batch, collect
from gmail_indeed import PREFIX, VERSION


def card(key: str, *lines: str) -> str:
    rows = "".join(f"<tr><td>{x}</td></tr>" for x in lines)
    return f'<table><tr><td><h2><a href="{PREFIX}{key}&amp;utm_source=test">Research Scientist</a></h2></td></tr>{rows}</table>'


def parse(html: str, key: str = "msg") -> list[Alert]:
    payload = {
        "mimeType": "text/html",
        "body": {"data": base64.urlsafe_b64encode(html.encode()).decode()},
    }
    return extract(payload, "indeed", key, "date")


def test_digest():
    one = card("aaa1", "Alpha", "Chicago, IL", "$70,000 - $90,000 a year", "Full-time")
    two = card("bbb2", "Beta", "New York, NY")
    a, b = parse(one + two + one)
    assert [(x.url, x.title, x.employer, x.location) for x in (a, b)] == [
        (PREFIX + "aaa1", "Research Scientist", "Alpha", "Chicago, IL"),
        (PREFIX + "bbb2", "Research Scientist", "Beta", "New York, NY"),
    ]
    assert a.salary == "$70,000 - $90,000 a year" and a.employment_type == "Full-time"
    assert a.parser == PARSER and a.indeed_version == VERSION and not a.conflict
    assert parse(one + card("aaa1", "Beta", "Chicago, IL"))[0].conflict


@pytest.mark.parametrize(
    "lines,expected",
    [
        (["Chicago, IL"], ("", "Chicago, IL")),
        (["Alpha LLC"], ("Alpha LLC", "")),
        (
            [
                "$75 an hour",
                "4.5 stars",
                "Apply now",
                "Full-time",
                "View jobs",
                "Remote",
            ],
            ("", "Remote"),
        ),
        (["Alpha", "Beta LLC"], ("", "")),
        (["Subscribe to job alerts", "New York, NY"], ("", "New York, NY")),
        (["Alpha", "3.9", "Chicago, IL 60601"], ("Alpha", "Chicago, IL 60601")),
    ],
)
def test_boundaries(lines, expected):
    first, second = parse(
        (card("aaa1", *lines) + card("aaa2", "Beta", "Boston, MA")).replace(
            "</table><table>", ""
        )
    )
    assert (first.employer, first.location) == expected
    assert (second.employer, second.location) == ("Beta", "Boston, MA")


def test_targeted_retry(tmp_path, capsys):
    path = tmp_path / "leads.sqlite3"
    prior = {
        "other": [
            Alert(
                "other",
                "date",
                "linkedin",
                "https://www.linkedin.com/jobs/view/123456",
                "Research Scientist",
                parser=PARSER,
            )
        ]
    }
    fresh = {}
    for i in range(8):
        m = f"retry{i}"
        prior[m] = [
            Alert(
                m,
                "date",
                "indeed",
                PREFIX + "aaa1",
                "Research Scientist",
                parser=PARSER,
                indeed_version=1,
            )
        ]
        fresh[m] = parse(card("aaa1", "Alpha", "Chicago, IL"), m)
    with closing(sqlite3.connect(path)) as db, db:
        Batch(prior).store(db)
        db.execute(
            "alter table gmail_messages add column indeed_version integer default 1"
        )
    with (
        patch("gmail_discovery.scan", return_value=(fresh, 8, 0)) as mock,
        patch("gmail_discovery.retrieve", return_value=[]),
    ):
        b = collect(tmp_path, path, [])
        assert mock.call_args.kwargs["retry"] == tuple(sorted(fresh))
        assert len(b.links) == 1 and not b.conflicts
        with closing(sqlite3.connect(path)) as db, db:
            b.store(db)
        mock.return_value = ({}, 0, 0)
        assert not collect(tmp_path, path, []).links
        assert not mock.call_args.kwargs["retry"]
    counts = inspect(path, provider="indeed")["counts"]
    assert (
        counts["unique_complete_undisputed"]
        == counts["unique_with_recovered_fields"]
        == 1
    )
    assert counts["references_with_recovered_fields"] == counts["valid_locations"] == 8
    assert "retry0" not in capsys.readouterr().out


def table(content: str) -> str:
    return f"<table><tr><td>{content}</td></tr></table>"


def nested(key: str, company: str, location: str, icon: bool, pay: str = "") -> str:
    logo = '<td><img alt=""></td>' if icon else ""
    details = table(f"<p>{company}</p>")
    details = (
        f"<table><tr><td>{details}</td></tr><tr><td><p>{location}</p></td></tr></table>"
    )
    layout = f"<table><tr>{logo}<td>{details}</td></tr></table>"
    inner = card(key, layout)
    sibling = table(f"<p>{pay}</p>") if pay else ""
    return f"<table><tr><td>{inner}</td></tr><tr><td>{sibling}</td></tr><tr><td><p>Other</p></td></tr></table>"


@pytest.mark.parametrize("icon", [False, True])
def test_nested_layout(icon):
    salary = "$80,000 - $90,000 a year"
    html = table(
        nested("aaaa", "Example", "Chicago, IL", icon, salary)
        + nested("bbbb", "12.34°", "Boston, MA", not icon)
    )
    a, b = parse(html)
    assert (a.url, a.title, a.employer, a.location, a.salary) == (
        PREFIX + "aaaa",
        "Research Scientist",
        "Example",
        "Chicago, IL",
        salary,
    )
    assert (b.url, b.title, b.employer, b.location, b.salary) == (
        PREFIX + "bbbb",
        "Research Scientist",
        "12.34°",
        "Boston, MA",
        "",
    )


def test_nested_incomplete():
    a, b = parse(
        table(
            nested("aaaa", "", "Chicago, IL", False)
            + nested("bbbb", "Demo LLC", "", True)
        )
    )
    assert (a.employer, a.location, b.employer, b.location) == (
        "",
        "Chicago, IL",
        "Demo LLC",
        "",
    )


def test_wrapper_cannot_supply_missing_identity():
    html = table(
        card("abcd", table("<p>Chicago, IL</p>"))
        + table("<p>Other LLC</p><p>Boston, MA</p><p>Full-time</p>")
    )
    (a,) = parse(html)
    assert (a.employer, a.location, a.employment_type) == (
        "",
        "Chicago, IL",
        "Full-time",
    )


def test_multipart_nested_html_has_precedence():
    def part(kind: str, body: str) -> dict:
        return {
            "mimeType": "text/" + kind,
            "body": {"data": base64.urlsafe_b64encode(body.encode()).decode()},
        }

    html = nested("abcd", "Example", "Boston, MA", True)
    plain = f"Research Scientist\n{PREFIX}abcd"
    (a,) = extract(
        {
            "mimeType": "multipart/alternative",
            "parts": [part("plain", plain), part("html", html)],
        },
        "indeed",
        "msg",
        "date",
    )
    assert (a.title, a.employer, a.location, a.indeed_version) == (
        "Research Scientist",
        "Example",
        "Boston, MA",
        2,
    )
