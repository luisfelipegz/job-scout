import imaplib
from email.message import EmailMessage
from typing import Any
from unittest.mock import patch

import pytest

from job_scout.config import Company
from job_scout.expansion import market
from job_scout.expansion.alerts import decode, marketplace


def message(domain: str = "linkedin.com", result: str = "pass") -> bytes:
    msg = EmailMessage()
    msg["From"] = "alerts@" + domain
    msg["Authentication-Results"] = (
        f"mx.google.com; dmarc={result} header.from={domain}"
    )
    msg["Message-ID"] = "<fiction@example.org>"
    msg.set_content(
        """<a href="https://www.linkedin.com/comm/jobs/view/123?trk=x">Physicist</a>
    <div>Example · Seattle, WA (Hybrid)</div>
    <p>Full-time</p><p>Posted: 2026-03-04</p><p>Work authorization: verify</p>
    <a href="https://jobs.lever.co/example/abc">Apply now</a>
    <a href="https://www.linkedin.com/jobs/view/other-456/">Engineer</a>
    <p>Another Company</p><p>New York</p>""",
        subtype="html",
    )
    return msg.as_bytes()


def test_cards() -> None:
    source, _, rows = decode(message(), "mx.google.com", "today")
    assert source == "linkedin" and len(rows) == 2
    assert rows[0]["published"] == "2026-03-04"
    assert rows[0]["authorization"] == "verify"
    assert rows[0]["arrangement"] == "Hybrid"
    assert rows[0]["application_url"].endswith("/example/abc")
    assert "published" not in rows[1] and rows[1]["received"] == "today"
    assert ("lever", "example") in market.candidates(rows, [], {})


def test_handshake_alert() -> None:
    msg = EmailMessage()
    msg["From"] = "alerts@mail.joinhandshake.com"
    msg["Authentication-Results"] = (
        "mx.google.com; dmarc=pass header.from=mail.joinhandshake.com"
    )
    msg["Message-ID"] = "<h@example.org>"
    msg.set_content(
        "https://school.joinhandshake.com/stu/jobs/72\nResearch Scientist\nExample\nNY"
    )
    assert (
        decode(msg.as_bytes(), "mx.google.com", "today")[2][0]["company"] == "Example"
    )


@pytest.mark.parametrize(
    "url",
    [
        "https://www.linkedin.com.evil.org/jobs/view/8",
        "https://www.linkedin.com@evil.org/jobs/view/8",
        "http://linkedin.com/jobs/view/8",
        "https://joinhandshake.com/jobs/unverified",
    ],
)
def test_spoof(url: str) -> None:
    assert marketplace(url) is None


def test_sender() -> None:
    for raw in (message("linkedin.com.evil.org"), message(result="fail")):
        with pytest.raises(ValueError):
            decode(raw, "mx.google.com", "now")


def test_repeat(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SCOUT_AUTHSERV", "mx.google.com")
    state: dict[str, Any] = {}
    with patch.object(market, "mailbox", return_value=[("a", message(), "today")]):
        assert market.collect(state, "linkedin")["alerts"] == 1
        assert not market.collect(state, "linkedin").get("alerts")
    with patch.object(market, "mailbox", side_effect=imaplib.IMAP4.error("sensitive")):
        assert market.collect(state, "handshake") == {"status": "error"}
    market.ingest(
        state,
        [
            {
                "title": "Physicist",
                "company": "Example",
                "url": "https://linkedin.com/jobs/view/123",
            }
        ],
        "index",
    )
    assert len(state["jobs"]) == 2
    assert state["jobs"]["linkedin:123"]["channels"] == ["email", "index"]


def test_application_and_holds() -> None:
    urls, titles = market.applications(
        [
            {
                "company": "Example",
                "title": "Engineer",
                "links": [
                    "https://app.joinhandshake.com/job-search/45?trk=abc",
                    "https://jobs.lever.co/example/abc?utm_source=ref",
                ],
            }
        ]
    )
    assert "handshake:45" in urls and "jobs.lever.co/example/abc?" in urls
    assert ("example", "engineer") in titles
    assert market.blocked({"company": "Handshake AI", "title": "Researcher"})
    assert market.blocked({"company": "Example", "title": "ML Internship"})
    assert not market.blocked({"company": "Example", "title": "Internal Research"})
    assert market.candidates(
        [{"company": "Alias"}], [Company("Test", "abc", aliases=("Alias",))], {}
    )


def test_private_no_writes(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(market, "ROOT", tmp_path)
    with (
        patch.object(market, "mailbox", side_effect=KeyError),
        patch.object(market, "retrieve") as fetch,
    ):
        assert market.collect({}, "linkedin")["status"] == "not configured"
        fetch.assert_not_called()
        assert not list(tmp_path.iterdir())


def test_reconcile_holds_and_dedup(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sqlite3
    from dataclasses import asdict
    from datetime import UTC, datetime

    from job_scout.models import JobPosting

    monkeypatch.setattr(market, "ROOT", tmp_path)
    db = sqlite3.connect(":memory:")
    db.executescript(
        "create table jobs(canonical,id,misses,queue,application,feedback,source,board,external_id,posting);create table historical_apps(job);"
    )
    j = JobPosting(
        "lever",
        "sample",
        "22",
        "Sample",
        "Research Scientist",
        "https://jobs.lever.co/sample/22",
        description="develop numerical models",
        published_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    f = {"jobs": [asdict(j)], "status": "complete"}
    state: dict[str, Any] = {}
    r = {
        "company": "Sample",
        "title": j.title,
        "url": "https://linkedin.com/jobs/view/123",
        "application_url": j.url,
    }
    market.ingest(
        state, [r, dict(r, url="https://app.joinhandshake.com/jobs/56")], "email"
    )
    feeds = {"lever:sample": f}
    with patch("job_scout.daily.load_settings") as settings:
        review = settings.return_value.assess.return_value
        review.queue = "review"
        review.fit.score = 56
        result = market.reconcile(db, state, [], [], feeds, "now")
        assert len(result["adjacent"]) == 1 and len(result["jobs"]) == 2
        assert result["jobs"]["linkedin:123"]["canonical"] == j.url
        state["jobs"]["linkedin:123"].pop("application_url")
        result = market.reconcile(
            db,
            state,
            [
                {
                    "company": "Sample",
                    "title": j.title,
                    "links": [j.url],
                    "source": "LinkedIn",
                }
            ],
            [],
            feeds,
            "now",
        )
        assert not result["adjacent"] and result["history"][0]["active_exact"]
        assert result["jobs"]["linkedin:123"]["held"]
        assert "canonical" not in result["jobs"]["linkedin:123"]
        f["status"] = "partial"
        assert not market.reconcile(db, state, [], [], feeds, "now")["adjacent"]
        assert not db.total_changes
    db.close()


def test_read_only_folder(monkeypatch: pytest.MonkeyPatch) -> None:
    from job_scout.expansion.alerts import mailbox

    monkeypatch.setenv("SCOUT_IMAP_USER", "sample@example.org")
    monkeypatch.setenv("SCOUT_IMAP_PASSWORD", "fictional")
    with patch("imaplib.IMAP4_SSL") as ssl:
        c = ssl.return_value.__enter__.return_value
        c.select.return_value = ("OK", [])
        c.response.return_value = ("UIDVALIDITY", [b"42"])
        c.uid.side_effect = [
            ("OK", [b"9"]),
            ("OK", [(b'1 (INTERNALDATE "01-Jan-2026 23:55:00 -0600"', message())]),
        ]
        result = list(mailbox("linkedin", set()))
        assert result[0][2].startswith("2026-01-02")
        c.select.assert_called_once_with("JobScout", readonly=True)
        assert "BODY.PEEK" in c.uid.call_args.args[2]
