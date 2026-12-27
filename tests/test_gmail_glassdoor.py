"""Synthetic Glassdoor cards, with no real message or posting identifiers."""

import base64
import sqlite3
from contextlib import closing
from unittest.mock import patch

import pytest

from gmail_alerts import extract, posting
from gmail_coverage import Coverage
from gmail_diagnostics import inspect, posting_id
from gmail_discovery import Batch, collect

SITE = "https://www.glassdoor.com"
BASE = SITE + "/partner/jobListing.htm?jobListingId="
REDIRECT = SITE + "/job-listing/api/rjtRedirect"
PROVIDER = "glassdoor"


def number(i: int) -> str:
    return str(1000000000000 + i)


def card(
    i: int,
    company: str = "Example",
    title: str = "Research Scientist",
    location: str = "Boston, MA",
    rating: bool = True,
) -> str:
    stars = "<span>4.1 ★</span>" if rating else ""
    return f"""<a href="{BASE}{number(i)}&amp;utm_source=example"><table>
    <tr><td><span></span><span><span><b>{company}</b></span>{stars}</span></td></tr>
    <tr><td><p>{title}</p><p>{location}</p><p>$90K - $120K (Employer est.)</p>
    <p>Easy Apply</p><p>2d</p></td></tr></table></a>"""


def parse(body: str, m: str = "demo"):
    return extract(
        {
            "mimeType": "text/html",
            "body": {"data": base64.urlsafe_b64encode(body.encode()).decode()},
        },
        PROVIDER,
        m,
        "date",
    )


def test_original_distribution():
    groups = [[1, 2], [3, 4, 5, 6, 7], [8, 9], [10, 11, 12, 13, 14], [1, 2, 15]]
    refs = []
    for i, group in enumerate(groups):
        html = "".join(card(n, company=f"Example {n}") for n in group)
        html += f'<a href="{REDIRECT}">Apply</a>' * (3 if i % 2 == 0 else 0)
        html += f'<a href="{SITE}/profile">Profile</a>' * 7
        cards = parse(html, str(i))
        assert [c.url for c in cards] == [BASE + number(n) for n in group]
        for c, n in zip(cards, group, strict=True):
            assert (c.title, c.employer, c.location, c.salary) == (
                "Research Scientist",
                f"Example {n}",
                "Boston, MA",
                "$90K - $120K (Employer est.)",
            )
        refs.extend(cards)
    assert len(refs) == 17 and len({c.url for c in refs}) == 15


def test_alias():
    url = SITE + "/job-listing/demo?jl=" + number(1)
    assert posting(url, PROVIDER) == BASE + number(1)
    assert posting_id(PROVIDER, BASE + number(1)) == number(1)
    assert posting_id(PROVIDER, SITE + "/jobs/demo?jl=123456") == "123456"
    assert not posting(BASE + number(1), "indeed")


@pytest.mark.parametrize(
    "url",
    [
        BASE + "123",
        BASE + "x" * 13,
        BASE + number(1) + "&jl=" + number(2),
        BASE + number(1) + "&jobListingId=" + number(1),
        BASE + number(1) + "&jl=",
        SITE + ".invalid/partner/jobListing.htm?jobListingId=" + number(1),
        SITE + "/profile?jl=" + number(1),
        REDIRECT + "?jl=" + number(1),
        SITE + "/job-listing/api/rjtRedirect?jobListingId=" + number(1),
        SITE + "/unsubscribe?jobListingId=" + number(1),
    ],
)
def test_invalid(url):
    assert not posting(url, PROVIDER)


def test_missing_and_repeated():
    a, b, c = parse(
        card(1, "", location="Remote")
        + card(2, "Demo", location="", rating=False)
        + card(3, title="")
    )
    assert (a.employer, a.location, b.employer, b.location, c.title) == (
        "",
        "Remote",
        "Demo",
        "",
        "",
    )
    (combined,) = parse(
        card(1, "") + card(1, location="").replace("Easy Apply", "Full-time")
    )
    assert (
        combined.employer == "Example"
        and combined.location == "Boston, MA"
        and combined.employment_type == "Full-time"
    )
    assert parse(card(1) + card(1, "Different"))[0].conflict


def test_recovery(tmp_path, capsys):
    path = tmp_path / "leads.sqlite3"
    coverage = Coverage()
    messages = {"retry": [], "empty": [], "other": []}
    for m in messages:
        coverage.observe(m, "indeed" if m == "other" else PROVIDER, "no_urls", {})
    with closing(sqlite3.connect(path)) as db, db:
        Batch(messages).store(db)
        coverage.save(db, 4)
    fresh = {"retry": parse(card(1), "retry"), "empty": []}
    with (
        patch("gmail_discovery.scan", return_value=(fresh, 2, 0)) as mock,
        patch("gmail_discovery.retrieve", return_value=[]),
    ):
        batch = collect(tmp_path, path, [])
        assert mock.call_args.kwargs["retry"] == ("empty", "retry")
        assert mock.call_args.args[1] == {"other"}
        with closing(sqlite3.connect(path)) as db, db:
            batch.store(db)
            batch.record_coverage(db)
            assert dict(
                db.execute("select message_id,glassdoor_version from gmail_messages")
            ) == {"empty": 1, "retry": 1, "other": 0}
            assert db.execute("pragma integrity_check").fetchone() == ("ok",)
            assert not db.execute("pragma foreign_key_check").fetchall()
        mock.return_value = ({}, 0, 0)
        assert (
            not collect(tmp_path, path, []).links and not mock.call_args.kwargs["retry"]
        )
    report = inspect(path, provider=PROVIDER)
    assert (
        report["counts"]["unique_complete_undisputed"]
        == report["counts"]["recovered_references"]
        == 1
    )
    assert '"recovered": true' in capsys.readouterr().out


def test_conflicting_and_compatible_aliases():
    alias = card(1).replace(BASE, SITE + "/job-listing/science?jl=")
    assert len(parse(alias + card(1))) == 1
    assert parse(alias + card(1, "Different"))[0].conflict
    assert not parse(f'<a href="{REDIRECT}">Researcher</a>')


def test_supplementary_fields_not_identity():
    (entry,) = parse(card(4, "4.8 stars", "Easy Apply", "Get more jobs"))
    assert not entry.title and not entry.location and not entry.employer
    first, second = parse(f'<a href="{BASE}{number(1)}"><img></a>' + card(2))
    assert not first.employer and not first.title and second.employer == "Example"


@pytest.mark.parametrize(
    "title", ["Applications Engineer", "Ratings Analyst", "Manager, Data Science"]
)
def test_valid_prefixes(title):
    assert parse(card(1, title=title))[0].title == title
