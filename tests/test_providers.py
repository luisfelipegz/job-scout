from unittest.mock import Mock, patch

import httpx
import pytest

from job_scout.config import Company
from job_scout.models import FetchResult
from job_scout.providers import PROVIDERS

URL = "https://example.org/job"
ROWS = {
    "greenhouse": {"id": 1, "title": "Developer", "absolute_url": URL},
    "lever": {
        "id": "1",
        "text": "Developer",
        "hostedUrl": URL,
        "categories": {"location": "Paris", "team": "AI"},
        "descriptionPlain": "Build",
        "lists": [{"text": "Skills", "content": "<li>Python</li>"}],
        "workplaceType": "remote",
        "createdAt": 123,
    },
    "ashby": {
        "id": "1",
        "title": "Developer",
        "jobUrl": URL,
        "isListed": True,
        "workplaceType": "OnSite",
        "descriptionHtml": "<p>Build</p>",
        "publishedAt": "2026-01-01T03:00:00+03:00",
    },
}
HOSTS = {
    "lever": "api.lever.co/v0/postings/team",
    "ashby": "api.ashbyhq.com/posting-api/job-board/team",
    "greenhouse": "boards-api.greenhouse.io/v1/boards/team/jobs",
}


def fetch(provider: str, *responses: httpx.Response) -> FetchResult:
    handler = Mock(side_effect=responses)
    with (
        httpx.Client(transport=httpx.MockTransport(handler)) as client,
        patch("time.sleep"),
    ):
        result = PROVIDERS[provider](Company("Example", "team", provider), client)
    for call in handler.call_args_list:
        req = call.args[0]
        assert req.method == "GET" and req.url.host + req.url.path == HOSTS[provider]
        if provider == "lever":
            assert req.url.params["mode"] == "json"
    return result


@pytest.mark.parametrize("provider", list(PROVIDERS))
def test_contract(provider: str) -> None:
    def feed(rows: list[object]) -> FetchResult:
        return fetch(
            provider,
            httpx.Response(200, json=rows if provider == "lever" else {"jobs": rows}),
        )

    assert feed([]).status == "complete"
    result = feed([ROWS[provider], None, {}])
    assert (result.status, result.invalid_count, result.received_count) == (
        "partial",
        2,
        3,
    )
    (job,) = result.jobs
    assert (job.source, job.board_id, job.job_id, job.url) == (
        provider,
        "team",
        "1",
        URL,
    )
    assert fetch(provider, httpx.Response(200, json={"bad": 1})).status == "failed"
    assert fetch(provider, httpx.Response(200, text="invalid")).status == "failed"
    assert (
        fetch(provider, httpx.Response(429, headers={"Retry-After": "100"})).status
        == "failed"
    )


def test_ashby_visibility_and_dates() -> None:
    row = ROWS["ashby"]
    result = fetch(
        "ashby", httpx.Response(200, json={"jobs": [row, dict(row, isListed=False)]})
    )
    (job,) = result.jobs
    assert result.status == "complete"
    assert job.description == "Build" and job.workplace_type == "on-site"
    assert (
        job.published_at and job.published_at.isoformat() == "2026-01-01T00:00:00+00:00"
    )


def test_lever_paging() -> None:
    offsets = []

    def respond(request: httpx.Request) -> httpx.Response:
        offsets.append(request.url.params["skip"])
        return httpx.Response(200, json=[ROWS["lever"]] if len(offsets) == 1 else [])

    with (
        patch("job_scout.providers.lever.PAGE_SIZE", 1),
        patch("time.sleep"),
        httpx.Client(transport=httpx.MockTransport(respond)) as client,
    ):
        result = PROVIDERS["lever"](Company("Example", "team", "lever"), client)
    assert offsets == ["0", "1"] and result.status == "complete"
    (job,) = result.jobs
    assert job.published_at is None and job.description == "Build Skills Python"
    assert (job.location, job.department, job.workplace_type) == (
        "Paris",
        "AI",
        "remote",
    )


@pytest.mark.parametrize(
    "second",
    [
        httpx.Response(403),
        httpx.Response(200, json=[ROWS["lever"]]),
        httpx.Response(200, json={}),
    ],
)
def test_lever_incomplete(second: httpx.Response) -> None:
    with patch("job_scout.providers.lever.PAGE_SIZE", 1):
        result = fetch("lever", httpx.Response(200, json=[ROWS["lever"]]), second)
    assert len(result.jobs) == 1 and result.status == "partial"


@pytest.mark.parametrize("provider", ["lever", "greenhouse", "ashby"])
@pytest.mark.parametrize(
    "timestamp", ["2026-01-01T01:30:00-04:00", "2026-01-01T01:30:00", None, "invalid"]
)
def test_publication_fields(provider: str, timestamp: str | None) -> None:
    from datetime import UTC, datetime

    row = {
        **ROWS[provider],
        "updated_at": "2026-01-02T00:00:00Z",
        "createdAt": 1700000000000,
    }
    if provider == "greenhouse":
        row["first_published"] = timestamp
    elif provider == "ashby":
        row["publishedAt"] = timestamp
    payload = [row] if provider == "lever" else {"jobs": [row]}
    job = fetch(provider, httpx.Response(200, json=payload)).jobs[0]
    expected = (
        datetime(2026, 1, 1, 5, 30, tzinfo=UTC)
        if timestamp and timestamp.endswith("-04:00") and provider != "lever"
        else None
    )
    assert job.published_at == expected
    assert job.updated_at == (
        datetime(2026, 1, 2, tzinfo=UTC) if provider == "greenhouse" else None
    )
