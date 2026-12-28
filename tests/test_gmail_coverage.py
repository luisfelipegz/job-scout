"""Offline synthetic mailbox and private diagnostic persistence."""

import base64
import json
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest

import gmail_alerts as alerts
from gmail_coverage import PROVIDERS, Coverage
from gmail_diagnostics import posting_id, providers
from gmail_discovery import Batch, collect

URLS = {
    "linkedin": "https://www.linkedin.com/jobs/view/123456",
    "indeed": "https://www.indeed.com/viewjob?jk=123456",
    "glassdoor": "https://www.glassdoor.com/jobs/example?jl=123456",
    "handshake": "https://app.joinhandshake.com/stu/jobs/123456",
    "efinancialcareers": "https://www.efinancialcareers.com/jobs-Example.id123456",
}


def mailbox(tmp_path, items, pages=None, seen=None, coverage=None, prior=None):
    stats = coverage or Coverage()
    _, addresses, _ = alerts.rules(alerts.CONFIG)

    def handle(request):
        params = request.url.params
        if "q" in params:
            index = int(params.get("pageToken", "0"))
            ids = pages[index] if pages else list(items)
            page = {"messages": [{"id": key} for key in ids]}
            if pages and index + 1 < len(pages):
                page["nextPageToken"] = str(index + 1)
            return httpx.Response(200, json=page)
        key = request.url.path.split("/")[-1]
        provider, kind = items[key]
        if kind == "failure":
            return httpx.Response(503)
        sender = next(k for k, v in addresses.items() if v == provider)
        host = sender.split("@")[1]
        if params["format"] == "metadata":
            headers = {
                "From": "other@" + host
                if kind == "sender"
                else "other@example.invalid"
                if kind == "unknown"
                else sender,
                "Subject": "security"
                if kind == "subject"
                else "New jobs for you confidential",
                "Authentication-Results": f"mx.google.com; dmarc={'fail' if kind == 'authentication' else 'pass'} header.from={host}",
            }
            return httpx.Response(
                200,
                json={
                    "id": key,
                    "sizeEstimate": 300,
                    "internalDate": int(time.time() * 1000),
                    "payload": {
                        "headers": [{"name": k, "value": v} for k, v in headers.items()]
                    },
                },
            )
        url = (
            URLS[provider]
            + ("&" if "?" in URLS[provider] else "?")
            + "utm_source=trackingsecret"
        )
        text = (
            "private body"
            if kind == "no_urls"
            else url
            if kind == "invalid_cards"
            else f"Title: Research Scientist\nEmployer: Example\n{url}"
        )
        return httpx.Response(
            200,
            json={
                "id": key,
                "payload": {
                    "mimeType": "image/png" if kind == "unsupported" else "text/plain",
                    "body": {"data": base64.urlsafe_b64encode(text.encode()).decode()},
                },
            },
        )

    with (
        patch.object(alerts.gmail_auth, "connected", return_value=True),
        patch.object(alerts.gmail_auth, "access", return_value="token-secret"),
        patch.object(
            alerts.httpx,
            "Client",
            return_value=httpx.Client(transport=httpx.MockTransport(handle)),
        ),
    ):
        done, n, errors = alerts.scan(
            tmp_path, seen or set(), coverage=stats, prior=prior
        )
    return Batch(done, n, errors, coverage=stats)


@pytest.mark.parametrize("provider", URLS)
def test_platform_accounting(tmp_path, provider):
    kinds = [
        "parsed",
        "sender",
        "subject",
        "authentication",
        "unsupported",
        "no_urls",
        "invalid_cards",
    ]
    batch = mailbox(tmp_path, {k: (provider, k) for k in kinds})
    c = batch.coverage.counts[provider]
    assert all(c[k] == 1 for k in kinds)
    assert c["examined"] == c["candidates"] == 7
    assert c["references"] == 2 and batch.coverage.requests == 12
    assert posting_id(provider, batch.messages["parsed"][0].url) == "123456"
    assert batch.messages["unsupported"] == []


def test_budget_and_pagination(tmp_path):
    items = {str(i): ("linkedin" if i < 20 else "indeed", "parsed") for i in range(22)}
    batch = mailbox(tmp_path, items)
    assert batch.examined == 20 and batch.coverage.requests == 41
    assert batch.coverage.counts["linkedin"]["examined"] == 20
    assert (
        batch.coverage.counts["unknown"]["deferred"] == 2
        and "indeed" not in batch.coverage.counts
    )
    with closing(sqlite3.connect(":memory:")) as db:
        batch.record_coverage(db)
        row = json.loads(
            db.execute("select summary from gmail_coverage_runs").fetchone()[0]
        )
        assert row["message_limit"] and row["counts"]["linkedin"]["duplicates"] == 19
    pages = [[str(i)] for i in range(4)]
    stats = mailbox(tmp_path, items, pages=pages, seen=set(items)).coverage
    assert stats.pages == 3 and stats.more_pages and stats.requests == 3
    assert stats.counts["unknown"]["skipped"] == 3
    with closing(sqlite3.connect(":memory:")) as db:
        stats.save(db, alerts.PARSER)
        assert json.loads(
            db.execute("select summary from gmail_coverage_runs").fetchone()[0]
        )["pagination_limit"]
    with patch("gmail_alerts.time.monotonic", side_effect=[0, 0, 16, 16]):
        stats = mailbox(tmp_path, items).coverage
    assert stats.time_limit and stats.counts["unknown"]["deferred"] == 22


def test_private_runs(tmp_path: Path, capsys):
    path = tmp_path / "leads.sqlite3"
    with closing(sqlite3.connect(path)) as db:
        db.execute("create table gmail_messages(message_id text primary key)")
        providers(path)
        assert "linkedin\t-" in capsys.readouterr().out
        items = {
            f"sensitive-{k}": ("indeed", k)
            for k in ("subject", "parsed", "unknown", "failure", "no_urls")
        }
        first = mailbox(tmp_path, items)
        assert (
            first.coverage.counts["unknown"]["sender"]
            == first.coverage.counts["unknown"]["errors"]
            == 1
        )
        with db:
            first.record_coverage(db)
        stats, prior = Coverage.load(db)
        second = mailbox(
            tmp_path, items, seen=set(first.messages), coverage=stats, prior=prior
        )
        assert (
            stats.counts["indeed"]["skipped"] == 2
            and stats.counts["indeed"]["repeated_rejections"] == 1
        )
        with db:
            second.record_coverage(db)
        dump = "\n".join(db.iterdump())
        assert db.execute("pragma integrity_check").fetchone() == ("ok",)
    before = path.read_bytes()
    with (
        patch.object(alerts.gmail_auth, "access", side_effect=AssertionError),
        patch.object(httpx.Client, "send", side_effect=AssertionError),
    ):
        providers(path, latest=True, detailed=True)
        latest = capsys.readouterr().out
        providers(path)
        all_runs = capsys.readouterr().out
    assert "indeed\t3\t1\t2" in latest and "indeed\t6\t4\t2" in all_runs
    assert all(p + "\t" in latest for p in PROVIDERS)
    assert path.read_bytes() == before
    for secret in (
        "sensitive-",
        "confidential",
        "private body",
        "trackingsecret",
        "token-secret",
        "@",
    ):
        assert secret not in dump and secret not in latest + all_runs


def test_version_recovery_and_outcomes(tmp_path):
    path = tmp_path / "leads.sqlite3"
    batch = mailbox(
        tmp_path,
        {
            "a": ("indeed", "unsupported"),
            "b": ("glassdoor", "parsed"),
            "c": ("linkedin", "parsed"),
        },
    )
    assert len(batch.links) == 2
    first, last = batch.links
    batch.outcomes[first] = "application duplicate"
    batch.conflicts.add(last)
    with closing(sqlite3.connect(path)) as db, db:
        batch.store(db)
        batch.record_coverage(db)
        assert batch.coverage.counts["glassdoor"]["application_duplicates"] == 1
        assert batch.coverage.counts["linkedin"]["conflicts"] == 1
    with (
        patch("gmail_discovery.scan", return_value=({}, 0, 0)) as scan,
        patch("gmail_discovery.retrieve", return_value=[]),
    ):
        collect(tmp_path, path, [])
        assert "a" in scan.call_args.args[1]
        with patch("gmail_discovery.PARSER", alerts.PARSER + 1):
            collect(tmp_path, path, [])
            assert "a" not in scan.call_args.args[1]


def test_timeout_is_unavailable_not_empty(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "leads.sqlite3"
    with closing(sqlite3.connect(path)) as db, db:
        Coverage().save(db, alerts.PARSER)
        Coverage(status="worker time limit").save(db, alerts.PARSER)
    providers(path, latest=True)
    output = capsys.readouterr().out
    assert "Worker time limit reached" in output and "indeed\t-" in output
    providers(path)
    assert "indeed\t0" in capsys.readouterr().out


@pytest.mark.parametrize(
    "provider,reason", [("handshake", "subject"), ("linkedin", "sender")]
)
def test_recovered_rejection_does_not_spend_a_slot(tmp_path, provider, reason):
    path = tmp_path / "leads.sqlite3"
    card = alerts.Alert(
        "recovered",
        "date",
        provider,
        URLS[provider],
        "Research Scientist",
        "Example",
        "Boston",
        parser=alerts.PARSER,
    )
    previous = Coverage()
    for key, outcome in [
        ("recovered", reason),
        ("unresolved", reason),
        ("ordinary", "parsed"),
    ]:
        previous.observe(key, provider, outcome, {})
    with closing(sqlite3.connect(path)) as db, db:
        Batch({"recovered": [card], "ordinary": [], "unresolved": []}).store(db)
        previous.save(db, alerts.PARSER)
    requests = []
    candidates = [
        "recovered",
        "ordinary",
        "unresolved",
        *(f"new{i}" for i in range(19)),
    ]

    def handler(req):
        if "q" in req.url.params:
            return httpx.Response(
                200, json={"messages": [{"id": k} for k in candidates]}
            )
        assert req.url.params["format"] == "metadata"
        key = req.url.path.split("/")[-1]
        requests.append(key)
        return httpx.Response(
            200,
            json={
                "id": key,
                "internalDate": int(time.time() * 1000),
                "sizeEstimate": 100,
                "payload": {"headers": []},
            },
        )

    for _ in range(2):
        requests.clear()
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
        assert requests == candidates[2:]
        assert batch.examined == 20 and batch.coverage.counts[provider]["skipped"] == 2
        assert previous.fingerprint("recovered") not in batch.coverage.observations
        with closing(sqlite3.connect(path)) as db, db:
            batch.record_coverage(db)
            assert Coverage.load(db)[1][previous.fingerprint("recovered")] == [
                provider,
                reason,
            ]


def test_explicit_recovery_respects_pause_despite_old_rejection(tmp_path):
    path = tmp_path / "leads.sqlite3"
    provider = "efinancialcareers"
    previous = Coverage()
    with closing(sqlite3.connect(path)) as db, db:
        for i, key in enumerate(["failed", "paused"]):
            previous.observe(key, provider, "subject", {})
            card = alerts.Alert(
                key,
                "date",
                provider,
                URLS[provider] + str(i),
                "Research Scientist",
                parser=alerts.PARSER,
                ef_version=1,
            )
            Batch({key: [card]}).store(db)
        previous.save(db, alerts.PARSER)
        db.execute(
            "ALTER TABLE gmail_messages ADD COLUMN ef_v2_failures INTEGER DEFAULT 1"
        )
        db.execute(
            "UPDATE gmail_messages SET ef_v2_failures=2 WHERE message_id='paused'"
        )
    with (
        patch("gmail_discovery.scan", return_value=({}, 0, 0)) as scan,
        patch("gmail_discovery.retrieve", return_value=[]),
    ):
        collect(tmp_path, path, [])
    assert scan.call_args.kwargs["retry"] == ("failed",)
    assert scan.call_args.args[1] == {"paused"}
