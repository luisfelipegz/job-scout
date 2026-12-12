import json
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import Mock, patch

import httpx
import pytest

from job_scout.config import load_company
from job_scout.models import FetchResult
from job_scout.providers.greenhouse import fetch_jobs

COMPANY = load_company(Path(__file__).parents[1] / "examples/config.example.toml")
ROW = json.loads(
    Path(__file__).with_name("fixtures").joinpath("greenhouse_jobs.json").read_text()
)["jobs"][0]


def fetch(payload: object) -> FetchResult:
    def respond(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert (
            str(request.url)
            == "https://boards-api.greenhouse.io/v1/boards/examplecapital/jobs?content=true"
        )
        return httpx.Response(200, json=payload)

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        return fetch_jobs(COMPANY, client)


def test_normalization() -> None:
    result = fetch({"jobs": [ROW], "meta": {"total": 1}})
    assert result.status == "complete"
    (job,) = result.jobs
    assert (job.job_id, job.title, job.location, job.department) == (
        "42",
        "Research Engineer",
        "Chicago",
        "Research",
    )
    assert job.description == "R&D Python"
    assert job.updated_at == datetime(2026, 1, 1, 14, tzinfo=UTC)
    assert job.published_at is None


def test_raw_html_and_publication() -> None:
    row = dict(
        ROW,
        content="<p>AI &amp; ML</p><script>hidden</script>Data",
        first_published="2025-01-01T00:00:00Z",
    )
    (job,) = fetch({"jobs": [row]}).jobs
    assert job.description == "AI & ML Data"
    assert job.published_at == datetime(2025, 1, 1, tzinfo=UTC)


def test_missing_optional() -> None:
    (job,) = fetch(
        {
            "jobs": [
                {
                    "id": 1,
                    "title": "ML",
                    "absolute_url": "https://example.org",
                    "updated_at": "bad",
                }
            ]
        }
    ).jobs
    assert job.location is None
    assert job.description is None
    assert job.updated_at is None


@pytest.mark.parametrize(
    "bad",
    [
        None,
        {},
        dict(ROW, id=None),
        dict(ROW, title=" "),
        dict(ROW, absolute_url="javascript:x"),
    ],
)
def test_partial(bad: object) -> None:
    result = fetch({"jobs": [ROW, bad]})
    assert result.status == "partial"
    assert (result.received_count, len(result.jobs), result.invalid_count) == (2, 1, 1)


def test_empty() -> None:
    assert fetch({"jobs": []}).status == "complete"
    assert fetch({"jobs": [], "meta": {"total": 1}}).status == "partial"


@pytest.mark.parametrize("payload", [{}, [], {"jobs": None}, {"jobs": "wrong"}])
def test_invalid(payload: object) -> None:
    assert fetch(payload).status == "failed"


@pytest.mark.parametrize(
    "error,attempts",
    [
        (httpx.ConnectError("private"), 2),
        (httpx.ReadTimeout("private"), 2),
        (httpx.Response(403), 1),
        (httpx.Response(404), 1),
        (httpx.Response(500), 2),
        (httpx.Response(429), 2),
        (httpx.Response(429, headers={"Retry-After": "120"}), 1),
        (httpx.Response(200, text="private"), 1),
    ],
)
def test_failure(error: Exception | httpx.Response, attempts: int) -> None:
    handler = Mock(side_effect=[error] * attempts)
    with (
        patch("job_scout.providers.greenhouse.time.sleep"),
        httpx.Client(transport=httpx.MockTransport(handler)) as client,
    ):
        result = fetch_jobs(COMPANY, client)
    assert result.status == "failed" and handler.call_count == attempts
    assert "private" not in str(result.errors)


def test_retry_recovers() -> None:
    handler = Mock(
        side_effect=[
            httpx.Response(429, headers={"Retry-After": "4"}),
            httpx.Response(200, json={"jobs": []}),
        ]
    )
    with (
        patch("job_scout.providers.greenhouse.time.sleep") as sleep,
        httpx.Client(transport=httpx.MockTransport(handler)) as client,
    ):
        assert fetch_jobs(COMPANY, client).status == "complete"
    sleep.assert_called_once_with(4)
