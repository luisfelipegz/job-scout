"""Synthetic Handshake digest and saved-search fixtures."""

import base64
import json
import sqlite3
import zlib
from unittest.mock import patch
from urllib.parse import urlencode

import pytest

import gmail_alerts as alerts
from gmail_coverage import Coverage

PREFIX = "https://app.joinhandshake.com/"
HOST = "email.g.joinhandshake.com"
OTHER = "email.notifications.joinhandshake.com"


def wrap(raw, host=HOST):
    token = base64.urlsafe_b64encode(zlib.compress(raw)).decode().rstrip("=")
    return f"https://{host}/c/{token}"


def link(n, host=HOST):
    return wrap(
        urlencode(
            {"source": "example", "l": PREFIX + f"job-search/{n}?source=test"}
        ).encode(),
        host,
    )


def row(n, employer, title, conditions, host=HOST, logo=None):
    url = link(n, host)
    return f'<table><tr><td><a href="{logo or url}"><img></a></td><td><a href="{url}"><div>{employer}</div><b>{title}</b><div>{conditions}</div></a></td></tr></table>'


TOP = (
    row(
        101,
        "Example Lab",
        "Research Scientist, Systems",
        "$100–120K/yr • Full-Time • Example, NY (Hybrid)",
    )
    + row(
        102, "Sample", "Research, Audio", "$120–180K/yr • Full-Time • City, CA (Onsite)"
    )
    + row(
        103,
        "Demo",
        "Applied Researcher",
        "$110–150K/yr • Full-Time • City, CA (Onsite)",
    )
)
SAVED = row(
    201, "Example", "Junior Analyst / BI Analyst", "Full-Time • Remote", OTHER
) + row(
    202,
    "Demo",
    "Engineering Graduate",
    "$20–30/hr • Part-Time • City, AZ +1 (Onsite)",
    OTHER,
)


def parse(html, plain="", key="one"):
    payload = {
        "mimeType": "multipart/alternative",
        "parts": [
            {
                "mimeType": "text/" + kind,
                "body": {"data": base64.urlsafe_b64encode(body.encode()).decode()},
            }
            for kind, body in [("plain", plain), ("html", html)]
        ],
    }
    with patch("socket.socket.connect", side_effect=AssertionError):
        return alerts.extract(payload, "handshake", key, "2026-01-01")


def test_top():
    cards = parse(
        TOP,
        "Example Lab\nResearch Scientist, Systems\n$100–120K/yr • Full-Time • Example, NY (Hybrid)",
    )
    assert [(c.url, c.employer, c.title) for c in cards] == [
        (PREFIX + "stu/jobs/101", "Example Lab", "Research Scientist, Systems"),
        (PREFIX + "stu/jobs/102", "Sample", "Research, Audio"),
        (PREFIX + "stu/jobs/103", "Demo", "Applied Researcher"),
    ]
    assert (
        cards[0].salary == "$100–120K/yr"
        and cards[0].location == "Example, NY (Hybrid)"
    )
    assert all(
        c.employment_type == "Full-Time" and not c.conflict and not c.snippet
        for c in cards
    )


def test_saved():
    cards = parse(SAVED)
    assert [
        (c.url, c.employer, c.title, c.location, c.salary, c.employment_type)
        for c in cards
    ] == [
        (
            PREFIX + "stu/jobs/201",
            "Example",
            "Junior Analyst / BI Analyst",
            "Remote",
            "",
            "Full-Time",
        ),
        (
            PREFIX + "stu/jobs/202",
            "Demo",
            "Engineering Graduate",
            "City, AZ +1 (Onsite)",
            "$20–30/hr",
            "Part-Time",
        ),
    ]


def test_repeat():
    assert len(parse(TOP + TOP)) == 3
    assert parse(TOP + TOP.replace("Example Lab", "Other Lab"))[0].conflict


def test_controls():
    assert not parse(
        f'<tr><td><a href="{link(303)}">View more jobs</a></td></tr><a href="{link(404)}">Unsubscribe</a>'
    )


def test_conflict():
    assert not parse(
        row(333, "Demo", "Scientist", "Full-Time • Remote", logo=link(334))
    )


@pytest.mark.parametrize(
    "url",
    [
        link(101, HOST + ".example"),
        link(101, "evil" + HOST),
        link(101).replace("https:", "http:"),
        link(101) + "?extra=1",
        link(101)[:-5],
        link(101) + "!",
        link(101) + "x" * 4096,
        wrap(b"l=x&pad=" + b"x" * 20000),
        wrap(b"l=%ZZ"),
        wrap(b"l=https://evil.example/jobs/123"),
        wrap(b"l=https://app.joinhandshake.com.evil.example/jobs/123"),
        wrap(
            b"l=https://app.joinhandshake.com/jobs/123&l=https://app.joinhandshake.com/jobs/124"
        ),
        wrap(b"l=https://app.joinhandshake.com/jobs/123&target=https://evil.example"),
        wrap(b"l=https://app.joinhandshake.com/jobs/123?url=https://evil.example"),
        wrap(b"l=https://app.joinhandshake.com/users/123"),
        wrap(b"l=https://app.joinhandshake.com/jobs/12x"),
        "https://" + HOST + "/c/AAAA",
    ],
)
def test_bad_destinations(url):
    from gmail_handshake import destination

    assert not destination(url)


def test_direct_and_plain():
    assert not parse("", "Example\nAnalyst\nFull-Time • Remote")
    assert (
        parse("", "Research Analyst\n" + PREFIX + "stu/jobs/101")[0].title
        == "Research Analyst"
    )
    c = parse(TOP, "Misleading text without a link")[0]
    assert (
        c.title == "Research Scientist, Systems"
        and c.handshake_version == 1
        and c.parser == 4
    )


def test_replay():
    from gmail_discovery import handshake_recovery

    db = sqlite3.connect(":memory:")
    db.execute(
        "CREATE TABLE gmail_messages(message_id TEXT PRIMARY KEY,parser INTEGER)"
    )
    cv = Coverage()
    for key, reason in [("one", "authentication"), ("two", "subject")]:
        cv.observe(key, "handshake", reason, {})
    cv.save(db, 4)
    db.commit()
    prior = Coverage.load(db)[1]
    messages = {"one": parse(TOP), "two": parse(SAVED, key="two")}
    expected = {k: {c.url for c in cards} for k, cards in messages.items()}
    for wrong in [messages | {"two": []}, {"one": messages["one"][:1]}, {"extra": []}]:
        with pytest.raises(ValueError):
            handshake_recovery(db, wrong, expected)
    with pytest.raises(RuntimeError), db:
        db.execute("BEGIN")
        handshake_recovery(db, messages, expected).store(db)
        raise RuntimeError
    assert not db.execute("SELECT * FROM gmail_messages").fetchall()
    with db:
        batch = handshake_recovery(db, messages, expected)
        batch.mark_known(set(batch.links))
        batch.store(db)
    assert not handshake_recovery(db, messages, expected).messages
    stored = db.execute("select evidence,outcome from gmail_postings").fetchall()
    assert len(stored) == 5
    for raw, outcome in stored:
        assert HOST not in raw and OTHER not in raw and "source=test" not in raw
        assert next(iter(json.loads(raw).values()))["handshake_version"] == 1
        assert outcome == "known"
    assert Coverage.load(db)[1] == prior
    db.close()


def test_existing_application_and_manual_archive_protection():
    import lead_bank
    import lead_recovery
    from job_scout.posting_identity import role

    first, second, third = parse(TOP)
    history = lead_bank.Submissions(roles={role(first.employer, first.title)})
    db = sqlite3.connect(":memory:")
    db.execute(
        "CREATE TABLE leads(job_id INTEGER PRIMARY KEY, fields TEXT, application_ref INTEGER)"
    )
    archived = lead_recovery.partial_lead(second, 1, "Review")
    archived.update(
        {
            "Archive reason": "Not interested",
            "Application URL": "https://example.org/other",
            "Source keys": "[]",
            "Notes": "keep",
        }
    )
    db.execute("INSERT INTO leads VALUES(1,?,NULL)", (json.dumps(archived),))
    protected = lead_bank.protections(db, history)
    assert protected.matches(first.employer, first.title, {first.url})
    assert protected.matches(second.employer, second.title, {second.url})
    assert not protected.matches(third.employer, third.title, {third.url})
    for i in (2, 3):
        row = lead_recovery.partial_lead(third, i, "Review")
        if i == 2:
            row.update(
                {"Application URL": "https://example.org/board", "Source keys": "[]"}
            )
        db.execute("INSERT INTO leads VALUES(?,?,NULL)", (i, json.dumps(row)))
    assert sum(g == "Review" for g, _ in lead_bank.selection(db, history)) == 1
    assert (
        json.loads(db.execute("SELECT fields FROM leads WHERE job_id=1").fetchone()[0])
        == archived
    )
    db.close()
