"""Synthetic messages and in-memory transports only."""

import base64
import hashlib
import json
import time
from io import BytesIO
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, quote, urlsplit

import httpx
import pytest

import gmail_alerts as alerts
import gmail_auth as auth

LINK = "https://www.linkedin.com/jobs/view/1234"
ATS = "https://jobs.lever.co/example/one"


def client(home: Path) -> None:
    path = home / "client.json"
    path.write_text(
        json.dumps({"installed": {"client_id": "test", "client_secret": "fake"}})
    )
    path.chmod(0o600)


@pytest.mark.parametrize("valid", [True, False])
def test_authorization(tmp_path: Path, valid: bool) -> None:
    client(tmp_path)
    params = {}

    def browser(url: str) -> bool:
        assert url.startswith("https://accounts.google.com/")
        params.update(parse_qs(urlsplit(url).query))
        return True

    # Drive the HTTP handler over in-memory streams without binding a port.
    def callback(server: auth.HTTPServer) -> None:
        assert params["scope"] == [auth.SCOPE] and params["code_challenge_method"] == [
            "S256"
        ]
        state = params["state"][0] if valid else "wrong"
        request = MagicMock()
        request.makefile.return_value = BytesIO(
            f"GET /callback?code=example&state={state} HTTP/1.0\r\nHost: 127.0.0.1:54321\r\n\r\n".encode()
        )
        server.RequestHandlerClass(request, ("127.0.0.1", 1), server)

    def bind(server: auth.HTTPServer) -> None:
        server.server_port = 54321

    with (
        patch.object(auth.HTTPServer, "server_bind", bind),
        patch.object(auth.HTTPServer, "server_activate"),
        patch.object(auth.HTTPServer, "handle_request", callback),
        patch.object(auth.webbrowser, "open", browser),
        patch.object(
            auth, "_exchange", return_value={"refresh_token": "example-refresh"}
        ) as exchange,
    ):
        if not valid:
            with pytest.raises(auth.AuthorizationError):
                auth.authorize(tmp_path)
            exchange.assert_not_called()
            assert not auth.connected(tmp_path)
            return
        auth.authorize(tmp_path)
        verifier = exchange.call_args.kwargs["code_verifier"]
        assert params["code_challenge"] == [
            base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
            .decode()
            .rstrip("=")
        ]
    assert (tmp_path / "grant.json").stat().st_mode & 0o777 == 0o600
    assert auth.connected(tmp_path)
    auth.disconnect(tmp_path)
    assert not auth.connected(tmp_path) and (tmp_path / "client.json").exists()


def test_missing_revoked_and_broader_scope(tmp_path: Path) -> None:
    with pytest.raises(auth.AuthorizationError, match="client.json"):
        auth.authorize(tmp_path)
    client(tmp_path)
    auth._save(tmp_path, "example")
    with patch.object(auth.http.client, "HTTPSConnection") as conn:
        resp = conn.return_value.getresponse.return_value
        resp.status = 200
        resp.read.return_value = json.dumps(
            {"access_token": "hidden", "scope": auth.SCOPE + " extra"}
        ).encode()
        with pytest.raises(auth.AuthorizationError, match="read-only"):
            auth.access(tmp_path)
        resp.read.return_value = b'{"error":"invalid_grant"}'
        with pytest.raises(auth.AuthorizationError, match="revoked"):
            auth.access(tmp_path)
    assert not auth.connected(tmp_path)


def part(text: str, mime: str = "text/plain") -> dict:
    return {
        "mimeType": mime,
        "body": {"data": base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")},
    }


@pytest.mark.parametrize(
    "platform,url",
    [
        ("linkedin", LINK),
        ("indeed", "https://www.indeed.com/viewjob?jk=123abc"),
        ("glassdoor", "https://www.glassdoor.com/job-listing/demo?jl=123456"),
        ("handshake", "https://app.joinhandshake.com/stu/jobs/1234"),
        (
            "efinancialcareers",
            "https://www.efinancialcareers.com/jobs-USA-NY-Test.id12345",
        ),
    ],
)
def test_platforms(platform: str, url: str) -> None:
    data = {
        "mimeType": "multipart/alternative",
        "parts": [
            part(
                f'<img src="https://example.org/pixel"><script>{LINK}</script><a href="{url}">R&amp;D Engineer</a><p>Démo · Chicago</p>',
                "text/html",
            ),
            part(f"{url}\n{ATS}\nTitle: Scientist\nEmployer: Example"),
            part(LINK) | {"filename": "hidden.txt"},
        ],
    }
    a, b = alerts.extract(data, platform, "m", "date")
    assert (a.title, a.employer, a.location) == ("R&D Engineer", "Démo", "Chicago")
    assert b.url == ATS and b.title == "Scientist" and not b.location
    assert not alerts.extract(part("unrecognized"), platform, "id", "date")
    assert not alerts.extract(
        part(url) | {"body": {"attachmentId": "id"}}, platform, "id", "date"
    )


@pytest.mark.parametrize(
    "link",
    [
        "http://jobs.lever.co/example/one",
        "https://jobs.lever.co@localhost/example/one",
        "https://127.0.0.1",
        "https://[broken",
        "https://linkedin.com.attacker.com/jobs/view/1234",
        "https://169.254.169.254/latest",
        "file:///etc/passwd",
        "javascript:void(0)",
        "https://jobs.lever.co/example/../one",
    ],
)
def test_unsafe_links(link: str) -> None:
    wrap = "https://www.linkedin.com/redirect?url="
    assert not alerts.posting(link, "linkedin")
    assert not alerts.posting(wrap + quote(link), "linkedin")
    assert alerts.posting(wrap + quote(ATS), "linkedin") == ATS
    assert not alerts.posting(wrap + quote(wrap + quote(ATS)), "linkedin")


def test_gmail_get_only(tmp_path: Path) -> None:
    auth._save(tmp_path, "example")
    labels = {"read": [], "unread": ["UNREAD"]}
    calls = []

    def handle(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET" and not request.content
        assert request.url.host == "gmail.googleapis.com"
        calls.append(request)
        if len(calls) == 1:
            return httpx.Response(401)
        assert request.headers["authorization"] == "Bearer renewed"
        params = request.url.params
        path = request.url.path
        base = "/gmail/v1/users/me/messages"
        if path == base:
            assert (
                "newer_than:14d" in params["q"]
                and "from:" in params["q"]
                and "subject:" not in params["q"]
                and "unread" not in params["q"]
            )
            return httpx.Response(
                200,
                json={
                    "messages": [
                        {"id": k}
                        for k in (
                            "read",
                            "unread",
                            "read",
                            "seen",
                            "personal",
                            "fake",
                            "security",
                            "spoof",
                            "old",
                        )
                    ]
                },
            )
        key = path.split("/")[-1]
        assert path == base + "/" + key and key != "seen"
        if params["format"] == "metadata":
            headers = {
                "From": "Jobs <jobs-noreply@linkedin.com>",
                "Subject": "New jobs for you",
                "Authentication-Results": "mx.google.com; dmarc=pass (p=reject) header.from=linkedin.com",
            }
            if key == "personal":
                headers["From"] = "Personal <person@example.org>"
            if key == "fake":
                headers["From"] = "jobs-noreply@linkedin.com <hacker@bad.org>"
            if key == "security":
                headers["Subject"] = "Security update for your job alert"
            if key == "spoof":
                headers["Authentication-Results"] = (
                    "mx.google.com; dmarc=fail header.from=linkedin.com"
                )
            return httpx.Response(
                200,
                json={
                    "id": key,
                    "sizeEstimate": 200,
                    "internalDate": 0 if key == "old" else int(time.time() * 1000),
                    "payload": {
                        "headers": [{"name": k, "value": v} for k, v in headers.items()]
                    },
                },
            )
        assert key in labels and params["format"] == "full"
        return httpx.Response(
            200, json={"id": key, "labelIds": labels[key], "payload": part(LINK)}
        )

    mock = httpx.Client(transport=httpx.MockTransport(handle))
    with (
        patch.object(alerts.httpx, "Client", return_value=mock),
        patch.object(auth, "access", side_effect=["expired", "renewed"]),
    ):
        done, n, errors = alerts.scan(tmp_path, {"seen"})
    assert n == 7 and not errors and set(done) == set(labels)
    assert labels == {"read": [], "unread": ["UNREAD"]}
    assert len(calls) == 11
    assert all(not card.title for cards in done.values() for card in cards)


def test_bad_content_and_limits(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        alerts.extract(
            {"mimeType": "text/plain", "body": {"data": "!!!"}}, "linkedin", "m", "d"
        )
    assert (
        alerts.extract({"mimeType": "multipart/mixed", "parts": []}, "indeed", "m", "d")
        == []
    )
    bad = tmp_path / "unsafe.toml"
    bad.write_text(
        'days=14\nsubjects=["jobs for you"]\n[senders]\nlinkedin=["jobs@linkedin.com.evil.org"]'
    )
    with pytest.raises(ValueError):
        alerts.rules(bad)


@pytest.mark.parametrize("action", ["connect_gmail", "disconnect_gmail", "none"])
def test_controls(action: str) -> None:
    import runpy
    import sys

    st = MagicMock()
    st.session_state = {"section": "Job Discovery"}
    st.columns.return_value = MagicMock(), MagicMock()
    st.button.side_effect = lambda label, **kw: kw.get("key") == action
    with (
        patch.dict(sys.modules, {"streamlit": st}),
        patch(
            "lead_bank.queues",
            return_value={"Priority": [], "Review": [], "Unclassified": []},
        ),
        patch("lead_bank.run_discovery") as discover,
        patch.object(auth, "connected", return_value=action != "connect_gmail"),
        patch.object(auth, "authorize") as authorize,
        patch.object(auth, "disconnect") as disconnect,
        patch.object(auth, "access") as access,
    ):
        runpy.run_path(str(Path(__file__).parents[1] / "app.py"))
    discover.assert_not_called()
    access.assert_not_called()
    assert authorize.call_count == int(action == "connect_gmail")
    assert disconnect.call_count == int(action == "disconnect_gmail")


def test_image_before_linkedin_card_and_duplicate_mime() -> None:
    html = f'<a href="{LINK}"><img src="https://example.org/img"></a><a href="{LINK}">Machine Learning Scientist</a><p>Example</p><p>New York</p><p>Salary: $100k</p>'
    cards = alerts.extract(
        {
            "mimeType": "multipart/alternative",
            "parts": [part(LINK), part(html, "text/html")],
        },
        "linkedin",
        "msg",
        "date",
    )
    assert len(cards) == 1
    assert (cards[0].title, cards[0].employer, cards[0].location, cards[0].salary) == (
        "Machine Learning Scientist",
        "Example",
        "New York",
        "$100k",
    )


def test_plain_linkedin_blocks_and_trailing_separator():
    rule = "-" * 57
    second, third, fourth = (LINK[:-4] + str(i) for i in (2345, 3456, 4567))
    text = f"""Your job alert
{rule}
Quantitative Researcher, PhD
Example Markets · Chicago, IL
View job: {LINK}?trk=abc
{rule}
{second}
C++ Engineer (3D)
Company: Chip Labs
{rule}
R&D Scientist II
Location: Remote
{third}
{rule}
{fourth}
{rule}
Unsubscribe
Manage alerts"""
    cards = alerts.extract(part(text), "linkedin", "m", "d")
    assert [(c.url, c.title, c.employer, c.location) for c in cards] == [
        (LINK, "Quantitative Researcher, PhD", "Example Markets", "Chicago, IL"),
        (second, "C++ Engineer (3D)", "Chip Labs", ""),
        (third, "R&D Scientist II", "", "Remote"),
        (fourth, "", "", ""),
    ]


def test_anchor_ownership_alternatives_and_missing_fields():
    second = LINK + "5"
    html = f"""<nav><a href="{second}">Home</a></nav>
    <article><a href="{LINK}"><img alt="Wrong" /></a>
    <a href="{LINK}?trk=logo"><b>ML Engineer</b></a><p class="company">Lab One</p></article>
    <article><a href="{second}">R&amp;D Engineer</a><span class="location">Boston</span>
    <a href="{second}">View job</a></article>
    <footer><a href="{LINK}">Account settings</a></footer>"""
    payload = {
        "mimeType": "multipart/alternative",
        "parts": [
            part(f"{LINK}\nML ENGINEER\nLocation: Chicago"),
            part(html, "text/html"),
        ],
    }
    first, last = alerts.extract(payload, "linkedin", "msg", "date")
    assert (first.url, first.title, first.employer, first.location) == (
        LINK,
        "ML Engineer",
        "Lab One",
        "Chicago",
    )
    assert (last.url, last.title, last.employer, last.location) == (
        second,
        "R&D Engineer",
        "",
        "Boston",
    )
    assert not (first.conflict or last.conflict)


def test_consecutive_links_do_not_steal_next_title():
    second = LINK + "9"
    data = f"{LINK}\nChip Scientist\nLab Two · Boston\nView job: {second}"
    first, last = alerts.extract(part(data), "linkedin", "m", "d")
    assert not (first.title or first.employer or first.location)
    assert (last.url, last.title, last.employer, last.location) == (
        second,
        "Chip Scientist",
        "Lab Two",
        "Boston",
    )


def test_duplicate_posting_disagreement():
    html = f'<a href="{LINK}">Research Scientist</a><a href="{LINK}">Accountant</a>'
    (card,) = alerts.extract(part(html, "text/html"), "linkedin", "m", "d")
    assert card.title == "Research Scientist" and card.conflict


@pytest.mark.parametrize(
    "text",
    [
        "-" * 57,
        "• — •",
        "1234",
        "***",
        "View job",
        "Unsubscribe",
        "Click here",
        "Tracking pixel",
        "https://example.org",
        "Jobs for you",
    ],
)
def test_invalid_titles(text):
    assert not alerts.valid_title(text)


@pytest.mark.parametrize(
    "text",
    ["C++ Developer", "C#/.NET Engineer", "3D R&D", "ML/AI PhD", "RF Engineer II"],
)
def test_technical_titles(text):
    assert alerts.valid_title(text)


def test_title_before_url_with_explicit_metadata_and_image_noise():
    html = f'<a href="{LINK}1"><img alt="Company"/></a><article><a href="{LINK}"><span>C++ Developer</span><span>Example · Boston</span></a></article>'
    plain = f"C++ Developer\n{LINK}\nEmployer: Example\nLocation: Boston"
    for payload in (part(html, "text/html"), part(plain)):
        (card,) = alerts.extract(payload, "linkedin", "m", "date")
        assert (card.url, card.title, card.employer, card.location) == (
            LINK,
            "C++ Developer",
            "Example",
            "Boston",
        )


@pytest.mark.parametrize(
    "heading",
    [
        "Jobs similar to Graduate Quantitative Researcher, PhD (2027 Start)",
        "Jobs similar to Applied Researcher",
        "Jobs similar to Quant Researcher",
        "Jobs similar to Quantitative Researcher (Multi-Asset)",
        "Jobs similar to Data Strategist",
        "More jobs like Software Engineer",
        "Roles related to AI Research",
    ],
)
def test_v4_section_heading_never_becomes_title(heading):
    assert not alerts.valid_title(heading)
    (card,) = alerts.extract(
        part(f'<a href="{LINK}">{heading}</a>', "text/html"), "linkedin", "m", "d"
    )
    assert card.url == LINK and not card.title and card.invalid_reason
    (card,) = alerts.extract(
        part(f"{heading}\nActual Scientist\nLab · Boston\nView job: {LINK}"),
        "linkedin",
        "m",
        "d",
    )
    assert card.title == "Actual Scientist"


def test_v4_card_metadata_and_accessible_link():
    second = LINK + "2"
    html = f"""<h2><a href="{LINK}">Jobs similar to Quant Researcher</a></h2>
    <article><a href="{LINK}" aria-label="View job: C++ Engineer at Example Labs in Boston">C++ Engineer</a>
    <span class="location">Hybrid</span></article>
    <article><a href="{second}">RF Scientist</a><a href="/company/beta">Beta</a>
    <p class="job-location">Chicago</p></article>"""
    first, last = alerts.extract(part(html, "text/html"), "linkedin", "m", "d")
    assert (first.title, first.employer, first.location) == (
        "C++ Engineer",
        "Example Labs",
        "Boston (Hybrid)",
    )
    assert (last.url, last.title, last.employer, last.location) == (
        second,
        "RF Scientist",
        "Beta",
        "Chicago",
    )
    assert not (first.conflict or last.conflict or first.invalid_reason)


def test_v4_mime_and_repeated_posting():
    html = f'<a href="{LINK}">R&amp;D Scientist</a><a class="job-company" href="{LINK}">Acme, Inc.</a>'
    plain = f"{LINK}\nR and D Scientist\nCompany: ACME\nLocation: Miami, FL"
    payload = {
        "mimeType": "multipart/alternative",
        "parts": [part(plain), part(html, "text/html")],
    }
    (card,) = alerts.extract(payload, "linkedin", "m", "d")
    assert (card.title, card.employer, card.location) == (
        "R&D Scientist",
        "Acme, Inc.",
        "Miami, FL",
    )
    assert not card.conflict


@pytest.mark.parametrize(
    "other,key",
    [("C# Engineer at Lab", "title"), ("C++ Engineer at Other", "employer")],
)
def test_v4_retains_conflicting_evidence(other, key):
    html = f'<a href="{LINK}">C++ Engineer at Lab</a><a href="{LINK}">{other}</a>'
    (card,) = alerts.extract(part(html, "text/html"), "linkedin", "m", "d")
    assert card.conflict and len(card.alternatives[key]) == 2


def test_heading_with_only_metadata_preserves_link_and_does_not_shift_company():
    (card,) = alerts.extract(
        part(f"Jobs similar to Developer\nExample · Boston\nView job: {LINK}"),
        "linkedin",
        "m",
        "d",
    )
    assert card.url == LINK and not card.title and card.invalid_reason


def test_v4_shared_heading_distinct_cards_and_missing_employer():
    text = f"""Jobs similar to Data Strategist
Quantitative Researcher
Location: Chicago
View job: {LINK}
Software Engineer at Beta
Location: Miami
View job: {LINK}2"""
    first, second = alerts.extract(part(text), "linkedin", "m", "d")
    assert (first.title, first.employer, first.location) == (
        "Quantitative Researcher",
        "",
        "Chicago",
    )
    assert (second.title, second.employer, second.location) == (
        "Software Engineer",
        "Beta",
        "Miami",
    )
