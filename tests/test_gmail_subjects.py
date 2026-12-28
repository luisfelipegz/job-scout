"""Synthetic provider templates and read-only metadata gating."""

import base64
import sqlite3
import time
from contextlib import closing
from email.header import Header
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest

import gmail_alerts as alerts
from gmail_coverage import Coverage
from gmail_discovery import collect

ADDED = {
    "donotreply@jobalert.indeed.com": "indeed",
    "noreply@glassdoor.com": "glassdoor",
    "emails@efinancialcareers.com": "efinancialcareers",
    "handshake@g.joinhandshake.com": "handshake",
    "handshake@notifications.joinhandshake.com": "handshake",
}
OLD = {
    "linkedin": ["jobalerts-noreply", "jobs-noreply"],
    "indeed": ["alert", "jobalerts"],
    "glassdoor": ["jobs", "jobagent"],
    "efinancialcareers": ["jobalerts", "jobs"],
    "handshake": ["notifications", "jobs"],
}
_, SENDERS, PHRASES = alerts.rules(alerts.CONFIG)
EXAMPLES = {
    "linkedin": [
        "Research Scientist at Example",
        "Example IS hiring for a Robotics Specialist",
        "『Optics』 job at Example",
        "Researcher, Ph.D. at Example",
        "New jobs: Engineer at Example",
        "Research Scientist",
        "Systems Engineer — PhD",
        "Analyst",
        "Senior C++ Developer",
    ],
    "indeed": [
        "Engineer at Example and 12 more new jobs",
        "Example + 8 more scientist jobs in Denver",
        "Researcher in Denver: Fellow at Example",
        "3 additional jobs",
        "New job recommendation for you",
    ],
    "glassdoor": [
        "Example and Demo are hiring in Denver — Apply now",
        "Scientist role at Example — you’re a great fit!",
        "Researcher at Demo and 4 more jobs in Denver for you",
        "Just in at Example this week: Engineer and more",
    ],
    "efinancialcareers": [
        "12 latest jobs picked for you",
        "Latest jobs matching your profile",
        "Your best job now: Fellow",
        "Recommended job — Fellow",
    ],
    "handshake": [
        "Top matches for Research Scientist",
        "You’re a top match for Designer and more",
        "New Researcher at Demo",
        "Scientist, Analyst and more",
        "New positions for you",
    ],
}


def headers(sender: str, subject: str, auth: str = "pass") -> dict[str, object]:
    return {
        "headers": [
            {"name": k, "value": v}
            for k, v in {
                "From": f"Alerts <{sender}>",
                "Subject": subject,
                "Authentication-Results": f"mx.google.com; dmarc={auth} header.from={sender.split('@')[1]}",
            }.items()
        ]
    }


def test_exact_senders() -> None:
    expected = {
        f"{user}@{alerts.DOMAINS[p]}": p for p, users in OLD.items() for user in users
    }
    assert SENDERS == expected | ADDED
    for sender, p in SENDERS.items():
        for phrase in PHRASES:
            assert alerts.authenticated(headers(sender, phrase), SENDERS, PHRASES) == p
        for text in EXAMPLES[p]:
            encoded = Header(text.upper().replace(" ", "\u202f  "), "utf-8").encode()
            assert (
                alerts.authenticated(headers(sender.upper(), encoded), SENDERS, PHRASES)
                == p
            )
        assert alerts.validation(
            headers(sender, EXAMPLES[p][0], "fail"), SENDERS, PHRASES
        ) == (p, "authentication")
        assert not alerts.authenticated(
            headers(sender + ".invalid", "New jobs"), SENDERS, PHRASES
        )


@pytest.mark.parametrize(
    "prefix",
    [
        "Application received",
        "Your application status",
        "Thank you for applying",
        "Rejection notice",
        "We regret to inform you",
        "Interview invitation",
        "Invitation to connect",
        "Recruiter correspondence",
        "You have a new message",
        "Your network",
        "Financial news",
        "Newsletter",
        "Weekly roundup",
        "Upgrade to Premium",
        "Promotional campaign",
        "Marketing",
        "Your account",
        "Security alert",
        "Password reset",
        "Sign-in attempt",
        "Verification code",
        "Re:",
        "Fwd：",
        "You were not selected",
        "Your application was submitted",
        "We won’t be moving forward with your application",
        "Someone viewed your profile",
        "Activate your subscription",
    ],
)
def test_exclusions_win(prefix: str) -> None:
    for p, examples in EXAMPLES.items():
        assert not alerts.alert_subject(
            p, f"{prefix}: {examples[0]} — New jobs", PHRASES
        )


@pytest.mark.parametrize(
    ("p", "subject"),
    [
        ("glassdoor", "Life at Demo"),
        ("handshake", "Weekly student activities"),
        ("efinancialcareers", "Today’s top news you might have missed"),
        ("indeed", "Researcher at Example"),
        ("linkedin", "Your weekly reminder"),
        ("linkedin", "Your order"),
        ("linkedin", "Someone mentioned you at Demo"),
        ("handshake", "New event at Example"),
        ("efinancialcareers", "Top matches for Analyst"),
        ("glassdoor", "What’s happening at Example"),
    ],
)
def test_mixed_purpose(p: str, subject: str) -> None:
    assert not alerts.alert_subject(p, subject, PHRASES)


def test_sender_query_and_reconsideration(tmp_path: Path) -> None:
    path = tmp_path / "leads.sqlite3"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(
            "create table gmail_messages(message_id text primary key,parser integer)"
        )
        previous = Coverage()
        for key, reason in (
            ("seen", "parsed"),
            ("old", "subject"),
            ("blocked", "sender"),
        ):
            db.execute("insert into gmail_messages values(?,4)", (key,))
            previous.observe(key, "indeed", reason, {})
        previous.save(db, 4)
    items = {
        str(i): (sender, EXAMPLES[p][0], "pass")
        for i, (sender, p) in enumerate(ADDED.items())
    }
    items.update(
        {
            "old": items["0"],
            "blocked": items["1"],
            "spoof": ("noreply@glassdoor.com.invalid", "New jobs", "pass"),
            "news": (
                "emails@efinancialcareers.com",
                "Newsletter: recommended job",
                "pass",
            ),
            "failed": ("noreply@glassdoor.com", "New jobs", "fail"),
        }
    )
    bodies = []

    def handler(req: httpx.Request) -> httpx.Response:
        args = req.url.params
        assert req.method == "GET"
        if "q" in args:
            query = args["q"]
            assert "subject:" not in query and query.split("{")[0].split() == [
                "newer_than:14d",
                "-has:attachment",
                "-in:spam",
                "-in:trash",
                "-in:sent",
                "-in:drafts",
            ]
            assert set(query.split("{")[1].rstrip("}").split()) == {
                "from:" + s for s in SENDERS
            }
            return httpx.Response(
                200, json={"messages": [{"id": k} for k in ["seen", *items]]}
            )
        key = req.url.path.split("/")[-1]
        assert key != "seen"
        if args["format"] == "metadata":
            return httpx.Response(
                200,
                json={
                    "id": key,
                    "internalDate": int(time.time() * 1000),
                    "sizeEstimate": 300,
                    "payload": headers(*items[key]),
                },
            )
        bodies.append(key)
        text = "Title: Researcher\nhttps://jobs.lever.co/example/demo"
        return httpx.Response(
            200,
            json={
                "id": key,
                "payload": {
                    "mimeType": "text/plain",
                    "body": {"data": base64.urlsafe_b64encode(text.encode()).decode()},
                },
            },
        )

    with (
        patch.object(alerts.gmail_auth, "connected", return_value=True),
        patch.object(alerts.gmail_auth, "access", return_value="synthetic"),
        patch("gmail_discovery.retrieve", return_value=[]),
        patch.object(
            alerts.httpx,
            "Client",
            return_value=httpx.Client(transport=httpx.MockTransport(handler)),
        ),
    ):
        batch = collect(tmp_path, path, [])
    assert (
        set(bodies) == set(items) - {"news", "spoof", "failed"} == batch.messages.keys()
    )
    assert batch.examined == 10
    counts = batch.coverage.counts
    assert counts["indeed"]["skipped"] == 1 and counts["indeed"]["parsed"] == 2
    assert (
        counts["unknown"]["sender"] == 1 and counts["glassdoor"]["authentication"] == 1
    )
    assert counts["efinancialcareers"]["subject"] == 1


HS_QUERY = '"Data Science": Scientist II - Analytics / Research Engineer and more'


def hs_headers(
    subdomain="g",
    subject="Example Student, are you a top candidate for Analyst, Engineer and more",
):
    host = f"{subdomain}.joinhandshake.com"
    payload = headers(f"handshake@{host}", subject)
    payload["headers"][2]["value"] = (
        f"mx.google.com; dkim=pass header.i=@{host} header.s=test; "
        "dkim=pass header.i=@mailer.example; "
        f"spf=pass (example) smtp.mailfrom=bounce@{host}; "
        "dmarc=pass (p=reject) header.from=joinhandshake.com"
    )
    return payload


@pytest.mark.parametrize(
    "host,subject",
    [
        (
            "g",
            "Example Student, are you a top candidate for Analyst, Engineer and more",
        ),
        ("notifications", HS_QUERY),
    ],
)
def test_handshake_parent(host, subject):
    assert alerts.alert_subject("handshake", subject, PHRASES)
    assert (
        alerts.authenticated(hs_headers(host, subject), SENDERS, PHRASES) == "handshake"
    )


@pytest.mark.parametrize(
    "old,new",
    [
        ("mx.google.com;", "mx.google.com.invalid;"),
        ("dmarc=pass", "dmarc=fail"),
        ("dmarc=pass", "dmarc=fail header.from=joinhandshake.com; dmarc=pass"),
        ("header.from=joinhandshake.com", "header.from=joinhandshake.com.invalid"),
        ("header.from=joinhandshake.com", "header.from=eviljoinhandshake.com"),
        (
            "header.from=joinhandshake.com",
            "header.from=g.joinhandshake.com; dmarc=fail header.from=joinhandshake.com",
        ),
        (
            "header.from=joinhandshake.com",
            "header.from=g.joinhandshake.com header.from=evil.example",
        ),
        ("dkim=pass", "dkim=fail"),
        ("spf=pass", "spf=fail"),
        ("@g.", "@notifications."),
        ("@g.", "@evilg."),
        ("header.i=@g.", "header.i=@other."),
        ("bounce@g.", "bounce@other."),
        (
            "dkim=pass header.i=@g.joinhandshake.com",
            "dkim=pass (header.i=@g.joinhandshake.com)",
        ),
        ("spf=pass", "spf=fail; spf=pass"),
    ],
)
def test_handshake_invalid_alignment(old, new):
    p = hs_headers()
    auth = p["headers"][2]
    auth["value"] = auth["value"].replace(old, new)
    assert alerts.validation(p, SENDERS, PHRASES) == ("handshake", "authentication")


@pytest.mark.parametrize("index", [0, 1, 2])
def test_handshake_missing_duplicate(index):
    p = hs_headers()
    entry = p["headers"].pop(index)
    assert not alerts.authenticated(p, SENDERS, PHRASES)
    p["headers"].extend([entry, entry])
    assert not alerts.authenticated(p, SENDERS, PHRASES)


@pytest.mark.parametrize(
    "subject",
    [
        '"Jobs": Account settings and more',
        '"Analytics": Networking events and more',
        '"Jobs": Premium offers and more',
        '"Jobs": Your application and more',
        '"Campus": Student activities and more',
        '"Campus": Workshops - Clubs / Groups and more',
        "Re: " + HS_QUERY,
    ],
)
def test_handshake_nonalerts(subject):
    assert not alerts.alert_subject("handshake", subject, PHRASES)


def test_handshake_exception_scoped():
    p = hs_headers()
    for sender in (
        "handshake@g.joinhandshake.com.invalid",
        "handshake@g.eviljoinhandshake.com",
        "other@g.joinhandshake.com",
    ):
        p["headers"][0]["value"] = sender
        assert not alerts.authenticated(p, SENDERS, PHRASES)
    p = hs_headers(subject="New jobs")
    for item in p["headers"]:
        item["value"] = item["value"].replace("joinhandshake.com", "linkedin.com")
    assert not alerts.authenticated(
        p, {"handshake@g.linkedin.com": "linkedin"}, PHRASES
    )
