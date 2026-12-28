"""Synthetic nested alerts. No mailbox or employer access."""

import base64
import json
import sqlite3
from dataclasses import replace

import pytest

from gmail_alerts import Alert, combine, extract
from gmail_discovery import Batch, linkedin_recovery, linkedin_targets, reference

URL = "https://www.linkedin.com/jobs/view/1100"
OTHER = URL + "2"
TITLE = "Full-time R&D Scientist | C++"
COMPANY = "Example Labs"


def parse(html="", plain="", message="sample"):
    parts = [
        {
            "mimeType": "text/" + kind,
            "body": {"data": base64.urlsafe_b64encode(body.encode()).decode()},
        }
        for kind, body in (("plain", plain), ("html", html))
        if body
    ]
    return extract(
        {"mimeType": "multipart/alternative", "parts": parts},
        "linkedin",
        message,
        "date",
    )


def anchor(
    url=URL, title=TITLE, company=COMPANY, place="Boston, MA (Remote)", extra=""
):
    return (
        f'<a href="{url}?trk=test"><table><tr><td><b>{title}</b></td></tr>'
        f"<tr><td>{company} · {place}</td></tr><tr><td>{extra}</td></tr></table></a>"
    )


@pytest.mark.parametrize(
    "badge",
    [
        "12 school alumni",
        "1 school alum",
        "2 connections",
        "1 connection",
        "Actively recruiting",
        "This company is actively hiring",
        "Easy Apply",
    ],
)
def test_social_and_promotion(badge):
    plain = f"Example is hiring for a {TITLE}. This is based on your preferences.\n{TITLE}\n{COMPANY}\nBoston\n{badge}\n{URL}"
    (c,) = parse(anchor(extra=badge), plain)
    assert (c.title, c.employer, c.location, c.conflict) == (
        TITLE,
        COMPANY,
        "Boston, MA (Remote)",
        False,
    )


@pytest.mark.parametrize("mode", ["Remote", "Hybrid", "On-site"])
@pytest.mark.parametrize("pay", ["$110,000-$140,000 / year", "£45–£55 / hour"])
def test_structured_card_and_repeat(mode, pay):
    place = f"Boston, MA ({mode})"
    (c,) = parse(
        f'<a href="{URL}"><img alt="logo"></a>'
        + anchor(place=place, extra=pay)
        + f'<a href="{URL}">{TITLE}</a><a href="{URL}">Apply now</a>'
    )
    assert (
        c.title,
        c.employer,
        c.location,
        c.salary,
        c.employment_type,
        c.url,
        c.conflict,
    ) == (TITLE, COMPANY, place, pay, "Full-time", URL, False)


def test_heading_and_independent_card():
    head = f'<h1><a href="{URL}"><span>Jobs similar to</span><b>Developer</b> at Example</a></h1>'
    cards = parse(
        head + anchor(OTHER), URL + "\nDeveloper\nExample\nBoston\n" + ("-" * 57)
    )
    heading = next(c for c in cards if c.url == URL)
    assert not heading.title and heading.invalid_reason == "section heading"
    (real,) = parse(anchor(), message="later")
    assert (
        combine([heading, real]).title == TITLE
        and not combine([real, heading]).conflict
    )
    (same,) = parse(head + anchor())
    assert same.title == TITLE and not same.invalid_reason


def test_adjacent_cards_and_explicit_snippet():
    cards = parse(
        anchor(extra="<p>Snippet: Build numerical tools.</p>")
        + anchor(OTHER, "Engineer", "Other Labs", "Denver, CO", "Contract")
    )
    assert [
        (c.url, c.title, c.employer, c.location, c.snippet, c.employment_type, c.salary)
        for c in cards
    ] == [
        (
            URL,
            TITLE,
            COMPANY,
            "Boston, MA (Remote)",
            "Build numerical tools.",
            "Full-time",
            "",
        ),
        (OTHER, "Engineer", "Other Labs", "Denver, CO", "", "Contract", ""),
    ]


@pytest.mark.parametrize(
    "place,conflict",
    [
        ("Boston", False),
        ("Boston, Massachusetts, United States", False),
        ("Boston, TX", True),
        ("Austin, TX", True),
        ("Boston, MA (On-site)", True),
    ],
)
def test_geographic_compatibility(place, conflict):
    (first,) = parse(anchor())
    (second,) = parse(anchor(place=place), message="second")
    for group in ([first, second], [second, first]):
        result = combine(group)
        assert result.conflict == conflict
        if not conflict:
            assert "Remote" in result.location and "," in result.location


def test_postal_code_is_not_a_competing_city():
    (c,) = parse(anchor(), f"{TITLE}\n{COMPANY}\n02110\n{URL}")
    assert not c.conflict and c.location == "Boston, MA (Remote)"


def test_preserve_contradictions():
    (c,) = parse(anchor(), f"{TITLE}\nDifferent Corp\nAustin, TX\n{URL}")
    assert c.conflict and set(c.alternatives) == {"employer", "location"}


def test_plain_separators_and_application():
    plain = (
        f"Scientist\nExample Labs\nDenver, CO\n3 connections\n{URL}\n"
        + ("-" * 57)
        + f"\nEngineer\nOther Labs\nRemote\nView job: {OTHER}"
    )
    assert [(c.title, c.employer, c.location) for c in parse(plain=plain)] == [
        ("Scientist", "Example Labs", "Denver, CO"),
        ("Engineer", "Other Labs", "Remote"),
    ]


def test_repeated_interleaved_and_missing():
    html = (
        anchor()
        + anchor(OTHER, "Engineer", "Other Labs", "Denver, CO")
        + anchor(extra="$40-$55 / hour")
    )
    first, second = parse(html)
    assert first.salary == "$40-$55 / hour" and not second.salary and not second.snippet
    assert first.employer == COMPANY and second.employer == "Other Labs"
    (unknown,) = parse(f'<a href="{OTHER}">R&amp;D Associate</a>')
    assert (
        unknown.title == "R&D Associate"
        and not unknown.employer
        and not unknown.location
    )


def test_revision_one_replay_scope_and_safety():
    from contextlib import closing

    with closing(sqlite3.connect(":memory:")) as db:
        assert linkedin_targets(db) == {}
        (good,) = parse(anchor())
        other = Alert(
            "other",
            "date",
            "handshake",
            "https://app.joinhandshake.com/stu/jobs/1100",
            parser=4,
        )
        with db:
            Batch(
                {"sample": [Alert("sample", "date", "linkedin", URL)], "other": [other]}
            ).store(db)
            db.execute(
                "UPDATE gmail_postings SET evidence=json_remove(evidence,'$.sample.parser') WHERE evidence LIKE '%sample%'"
            )
            db.execute(
                "CREATE TABLE leads(job_id INTEGER,fields TEXT,application_ref TEXT)"
            )
            db.execute(
                "INSERT INTO leads VALUES(-1,?, 'submitted')",
                (
                    json.dumps(
                        {
                            "Archived": True,
                            "Notes": "keep",
                            "Fit rating": 2,
                            "Replacement": -2,
                        }
                    ),
                ),
            )
            db.execute("CREATE TABLE applications(id INTEGER)")
            db.execute("INSERT INTO applications VALUES(1)")
        before = db.execute("SELECT * FROM leads").fetchall()
        postings = db.execute("SELECT * FROM gmail_postings").fetchall()
        assert linkedin_targets(db) == {"sample": {URL}}
        with db:
            linkedin_recovery(db, {"sample": [replace(good, employer="")]}).store(db)
        assert linkedin_targets(db) == {"sample": {URL}}
        assert postings == db.execute("SELECT * FROM gmail_postings").fetchall()
        with db:
            linkedin_recovery(db, {"sample": [good], "other": [other]}).store(db)
        assert not linkedin_targets(db)
        new = db.execute("SELECT * FROM gmail_postings").fetchall()
        assert new[1] == postings[1]
        record = json.loads(new[0][1])["sample"]
        assert record["linkedin_version"] == 1 and record["parser"] == 4
        assert record["history"] == [json.loads(postings[0][1])["sample"]]
        assert db.execute("SELECT * FROM leads").fetchall() == before
        assert db.execute("SELECT * FROM applications").fetchall() == [(1,)]
        count = db.total_changes
        linkedin_recovery(db, {"sample": [good]}).store(db)
        assert db.total_changes == count


@pytest.mark.parametrize(
    "failure", ["empty", "conflict", "wrong_url", "missing_sibling", "wrong_message"]
)
def test_failed_recovery_bounded(failure):
    from contextlib import closing

    with closing(sqlite3.connect(":memory:")) as db:
        first, second = parse(anchor() + anchor(OTHER))
        with db:
            Batch(
                {"sample": [replace(c, linkedin_version=0) for c in (first, second)]}
            ).store(db)
        before = db.execute("SELECT * FROM gmail_postings").fetchall()
        candidates = {
            "empty": [],
            "conflict": [replace(first, conflict=True), second],
            "wrong_url": [replace(first, url=URL + "5"), second],
            "missing_sibling": [first],
            "wrong_message": [replace(first, message="other"), second],
        }
        for _ in range(2):
            assert linkedin_targets(db)
            with db:
                batch = linkedin_recovery(db, {"sample": candidates[failure]})
                assert not batch.links and batch.linkedin_incomplete == {"sample"}
                batch.store(db)
        assert not linkedin_targets(db)
        assert db.execute("SELECT * FROM gmail_postings").fetchall() == before


def test_synthetic_snapshot_recovery():
    from contextlib import closing

    # Six reference headings, one of which also has an independent card.
    replay = {}
    old = {}
    n = 0
    for i, size in enumerate([6] * 8 + [10] * 5 + [1, 6, 6, 5]):
        m = f"demo{i}"
        html = ""
        if 8 <= i <= 13:
            head = 0 if i == 8 else 200 + i
            html = f'<h1><a href="{URL}{head}">Jobs similar to Developer at Example</a></h1>'
        for _ in range(size):
            number = n % 103
            html += anchor(
                URL + str(number),
                f"Developer {number}",
                place="Denver, CO",
                extra="$50-$65 / hour" if n < 22 else "",
            )
            n += 1
        replay[m] = parse(html, message=m)
        old[m] = [Alert(m, "date", "linkedin", c.url, parser=4) for c in replay[m]]
    with closing(sqlite3.connect(":memory:")) as db:
        with db:
            Batch(old).store(db)
        targets = linkedin_targets(db)
        assert len(targets) == 17 and sum(map(len, targets.values())) == 122
        with db:
            b = linkedin_recovery(db, replay)
            assert not b.conflicts and not b.linkedin_incomplete
            assert (
                len(b.links) == 108
                and sum(bool(combine(cs).title) for cs in b.links.values()) == 103
            )
            assert (
                sum(bool(c.title) for cards in b.messages.values() for c in cards)
                == 116
            )
            assert (
                sum(bool(c.salary) for cards in b.messages.values() for c in cards)
                == 22
            )
            b.store(db)
        assert not linkedin_targets(db)
        assert not linkedin_recovery(db, replay).links
        assert db.execute("pragma integrity_check").fetchall() == [("ok",)]
        assert db.execute("pragma foreign_key_check").fetchall() == []


def test_digest_first_url_and_repeated_apply():
    heading = URL + "3"
    html = (
        f'<h1><a href="{heading}">Jobs similar to Scientist at Sample</a></h1>'
        + anchor()
        + anchor(OTHER, "Engineer", "Other Labs", "Denver, CO")
    )
    plain = (
        f"{heading}\n{TITLE}\n{COMPANY}\nBoston\n{URL}\n"
        + ("-" * 57)
        + f"\nApply now\n{URL}\nRelated jobs\nEngineer\nOther Labs\nDenver\n{OTHER}"
    )
    cards = {c.url: c for c in parse(html, plain)}
    assert not cards[heading].title
    assert cards[OTHER].title == "Engineer" and cards[OTHER].employer == "Other Labs"
    assert not any(c.conflict for c in cards.values())


def test_plain_only_compensation_and_social():
    (c,) = parse(
        plain=f"Developer\nExample Labs\nBoston, MA\n$40-$60 / hour\nFull-time\n2 school alumni\n{URL}"
    )
    assert (c.title, c.employer, c.location, c.salary, c.employment_type) == (
        "Developer",
        "Example Labs",
        "Boston, MA",
        "$40-$60 / hour",
        "Full-time",
    )


def test_split_title_and_repeated_plain():
    title = "Engineer at Scale"
    (c,) = parse(anchor(title=title), f"{title}\nExample Labs\nBoston\n{URL}")
    assert c.title == title and not c.conflict


def test_promo_cannot_supply_title():
    (c,) = parse(
        plain=f"This company is actively hiring\n2 school alumni\n1 connection\n{URL}"
    )
    assert not c.title


def test_cross_message_conflict_does_not_advance_revision():
    from contextlib import closing

    with closing(sqlite3.connect(":memory:")) as db:
        replay = {
            m: parse(anchor(place=place), message=m)
            for m, place in [("first", "Boston, MA"), ("second", "Austin, TX")]
        }
        with db:
            Batch(
                {
                    m: [replace(cs[0], linkedin_version=0, location="")]
                    for m, cs in replay.items()
                }
            ).store(db)
        before = db.execute("SELECT * FROM gmail_postings").fetchall()
        with db:
            batch = linkedin_recovery(db, replay)
            assert batch.conflicts and batch.linkedin_incomplete == set(replay)
            batch.store(db)
        assert db.execute("SELECT * FROM gmail_postings").fetchall() == before
        assert set(linkedin_targets(db)) == set(replay)


def nested(
    url=URL,
    title=TITLE,
    company=COMPANY,
    place="Boston, MA (Hybrid)",
    extra="",
    inner=None,
):
    return f"""<a href="{url}?trk=outer"><table><tbody><tr><td>
        <a href="{inner or url}?trk=title"><strong>{title}</strong></a>
        </td></tr><tr><td><table><tr><td>{company} · {place}</td></tr></table></td></tr>
        <tr><td>{extra}</td></tr></tbody></table></a>"""


@pytest.mark.parametrize(
    "extra,pay",
    [
        ("", ""),
        ("<span>$90K-$120K / year</span>", "$90K-$120K / year"),
        (f'<a href="{URL}">Apply now</a>', ""),
        (
            f'<a href="{URL}"><img alt="logo"></a><b>$40-$60 / hour</b>',
            "$40-$60 / hour",
        ),
    ],
)
def test_nested_outer_owner(extra, pay):
    html = f'<a href="{URL}"><img alt="company"></a>' + nested(extra=extra)
    (c,) = parse(html)
    assert (c.title, c.employer, c.location, c.salary, c.url, c.conflict) == (
        TITLE,
        COMPANY,
        "Boston, MA (Hybrid)",
        pay,
        URL,
        False,
    )


def test_nested_distinct_ids_quarantined():
    cards = parse(nested(inner=OTHER, extra="$45 / hour"))
    assert {c.url for c in cards} == {URL, OTHER}
    assert all(
        c.conflict and not c.employer and not c.salary and not c.location for c in cards
    )


def test_nested_neighbors_and_repetition():
    first, second = parse(
        nested() + nested(OTHER, "Engineer", "Other Labs", "Denver, CO", "$60 / hour")
    )
    (later,) = parse(
        nested(place="Boston, Massachusetts, United States"), message="again"
    )
    merged = combine([first, later])
    assert not merged.conflict and merged.location == "Boston, MA (Hybrid)"
    assert first.employer == COMPANY and not first.salary
    assert (second.title, second.employer, second.location, second.salary) == (
        "Engineer",
        "Other Labs",
        "Denver, CO",
        "$60 / hour",
    )


@pytest.mark.parametrize("malformed", [True, False])
def test_recovery_independent_of_disputed_neighbors(malformed):
    from contextlib import closing

    with closing(sqlite3.connect(":memory:")) as db:
        replay = {
            m: parse(anchor(url=u, place=p), message=m)
            for m, u, p in [
                ("a", URL, "Boston, MA"),
                ("b", URL, "Seattle, WA"),
                ("safe", OTHER, "Miami, FL"),
            ]
        }
        with db:
            Batch(
                {m: [replace(cs[0], linkedin_version=0)] for m, cs in replay.items()}
            ).store(db)
        before = db.execute(
            "SELECT evidence FROM gmail_postings WHERE posting_key=?", (reference(URL),)
        ).fetchone()
        assert before is not None
        if malformed:
            replay["b"] = []
        for n in range(2):
            with db:
                batch = linkedin_recovery(db, replay)
                assert set(batch.messages) == ({"safe"} if n == 0 else set())
                assert batch.linkedin_incomplete == {"a", "b"}
                batch.store(db)
            assert (
                before
                == db.execute(
                    "SELECT evidence FROM gmail_postings WHERE posting_key=?",
                    (reference(URL),),
                ).fetchone()
            )
        assert not linkedin_targets(db)
        record = json.loads(
            db.execute(
                "SELECT evidence FROM gmail_postings WHERE posting_key=?",
                (reference(OTHER),),
            ).fetchone()[0]
        )["safe"]
        assert len(record["history"]) == 1 and record["linkedin_version"] == 1


def test_nested_repeated_across_messages_and_rollback():
    from contextlib import closing

    with closing(sqlite3.connect(":memory:")) as db:
        replay = {
            m: parse(nested(place=place), message=m)
            for m, place in [
                ("early", "Boston, MA (Hybrid)"),
                ("later", "Boston, Massachusetts, United States"),
            ]
        }
        with db:
            Batch(
                {
                    m: [replace(cs[0], linkedin_version=0, location="")]
                    for m, cs in replay.items()
                }
            ).store(db)
        before = db.execute("SELECT evidence FROM gmail_postings").fetchall()
        with pytest.raises(RuntimeError), db:
            linkedin_recovery(db, replay).store(db)
            raise RuntimeError("cancel transaction")
        assert before == db.execute("SELECT evidence FROM gmail_postings").fetchall()
        with db:
            b = linkedin_recovery(db, replay)
            assert not b.conflicts and len(b.messages) == 2
            b.store(db)
        assert not linkedin_targets(db)


def test_transitive_failure_stops_at_unrelated_digest():
    from contextlib import closing

    with closing(sqlite3.connect(":memory:")) as db:
        replay = {
            m: parse(html, message=m)
            for m, html in [
                ("broken", nested()),
                ("bridge", nested() + nested(OTHER)),
                ("linked", nested(OTHER)),
                ("safe", nested(URL + "9")),
            ]
        }
        with db:
            Batch(
                {
                    m: [replace(c, linkedin_version=0) for c in cs]
                    for m, cs in replay.items()
                }
            ).store(db)
        replay["broken"] = []
        with db:
            b = linkedin_recovery(db, replay)
            assert b.linkedin_incomplete == {"broken", "bridge", "linked"}
            assert set(b.messages) == {"safe"}
            assert set(b.links) == {reference(URL + "9")}
            b.store(db)
        assert set(linkedin_targets(db)) == b.linkedin_incomplete
