"""Production SmartRecruiters contract, independent of private pilot storage."""

from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import Mock, patch

import httpx
import pytest

from job_scout.config import Company
from job_scout.models import FetchResult
from job_scout.providers import PROVIDERS
from job_scout.providers.common import DailyClient

BOARD = Company("Lab", "Lab", "smartrecruiters")
ROW: dict[str, Any] = {
    "id": "123",
    "company": {"identifier": "Lab", "name": "Lab"},
    "name": "Research Scientist",
    "location": {"country": "us", "city": "Chicago", "region": "IL"},
    "visibility": "PUBLIC",
}
DETAIL: dict[str, Any] = {
    **ROW,
    "postingUrl": "https://jobs.smartrecruiters.com/Lab/123-research-scientist",
    "active": True,
    "jobAd": {"sections": {"qualifications": {"text": "<p>Python</p>"}}},
    "typeOfEmployment": {"label": "Contract"},
    "releasedDate": "2026-01-01T00:00:00Z",
    "refNumber": "REQ",
}


def page(*rows: object, offset: int = 0, total: int | None = None) -> dict[str, Any]:
    return {
        "offset": offset,
        "totalFound": len(rows) if total is None else total,
        "content": rows,
    }


def fetch(*responses: object, company: Company = BOARD) -> FetchResult:
    handler = Mock(
        side_effect=[
            r if isinstance(r, httpx.Response) else httpx.Response(200, json=r)
            for r in responses
        ]
    )
    with DailyClient(transport=httpx.MockTransport(handler)) as client:
        result = PROVIDERS["smartrecruiters"](company, client)
    for call in handler.call_args_list:
        req = call.args[0]
        assert req.method == "GET" and req.url.host == "api.smartrecruiters.com"
        if req.url.path.endswith("/postings"):
            assert req.url.params["country"] == "us"
    return result


def test_scoped_board() -> None:
    result = fetch(
        page(ROW, total=2),
        page(dict(ROW, id="456", name="Receptionist"), offset=1, total=2),
        DETAIL,
    )
    assert result.status == "complete"
    (job,) = result.jobs
    assert job.description == "Python" and job.employment_type == "Contract"
    assert job.published_at is None and job.requisition_id == "REQ"
    assert (
        job.source == "smartrecruiters"
        and job.board_id == "Lab"
        and job.job_id == "123"
    )
    assert fetch(page()).status == "complete"
    assert not fetch(page(ROW), dict(DETAIL, active=False)).jobs
    assert fetch(
        page(dict(ROW, name="Edited Title")),
        dict(DETAIL, name="Edited Title"),
        company=replace(BOARD, tracked_ids=frozenset({"123"})),
    ).jobs


@pytest.mark.parametrize(
    "detail",
    [
        None,
        {},
        dict(DETAIL, active=None),
        dict(DETAIL, id="wrong"),
        dict(DETAIL, company={"identifier": "Elsewhere", "name": "Other"}),
        dict(DETAIL, postingUrl="https://other.example/Lab/123"),
        dict(DETAIL, visibility="INTERNAL"),
        httpx.Response(429, headers={"Retry-After": "120"}),
    ],
)
def test_rejected_details(detail: object) -> None:
    result = fetch(page(ROW), detail)
    assert not result.jobs and result.status == "partial"


def test_incomplete_index_and_budget() -> None:
    assert fetch(page(ROW, total=2), page(ROW, offset=1, total=2)).status == "failed"
    assert fetch(page(ROW, total=2), page(offset=1, total=2)).status == "failed"
    assert fetch(page(None)).status == "failed"
    assert fetch(httpx.Response(429, headers={"Retry-After": "120"})).status == "failed"
    with (
        patch("job_scout.providers.smartrecruiters.MAX_DETAILS", 1),
        patch("time.time", return_value=0),
    ):
        result = fetch(page(ROW, dict(ROW, id="456")), DETAIL)
        assert result.status == "partial" and len(result.jobs) == 1
        with patch("time.time", return_value=86400):
            next_day = fetch(
                page(ROW, dict(ROW, id="456")),
                dict(
                    DETAIL,
                    id="456",
                    postingUrl="https://jobs.smartrecruiters.com/Lab/456",
                ),
            )
            assert next_day.status == "partial" and next_day.jobs[0].job_id == "456"


def test_daily_scope_history_and_retry(tmp_path: Path) -> None:
    from job_scout import daily, storage
    from job_scout.preferences import Search
    from job_scout.priority import Policy
    from job_scout.profile import load_profile

    settings = daily.Settings(
        load_profile(Path("examples/profile.example.toml")), Search(), Policy(), "fixed"
    )
    original = fetch(page(ROW), DETAIL)
    limited = fetch(page(ROW), httpx.Response(429, headers={"Retry-After": "120"}))
    path = tmp_path / "local.db"
    with storage.database(path, create=True) as db:
        with patch.dict(PROVIDERS, {"smartrecruiters": lambda *_: original}):
            daily.daily(db, [BOARD], settings, False)
        storage.track(db, 1, "not_interested", None, None, reason="preference")
    with storage.database(path) as db:
        with patch.dict(PROVIDERS, {"smartrecruiters": lambda *_: limited}):
            assert daily.daily(db, [BOARD], settings, False)[1] == 1
        assert db.execute("SELECT misses FROM jobs").fetchone()[0] == 0
        with (
            patch.dict(PROVIDERS, {"smartrecruiters": lambda *_: original}),
            patch.object(
                daily.Settings,
                "assess",
                side_effect=AssertionError("unexpected rescore"),
            ),
        ):
            digest, status = daily.daily(db, [BOARD], settings, False)
        assert (
            status == 0
            and "unchanged 1" in digest
            and "Active recommendations 0" in digest
        )
        assert tuple(db.execute("SELECT id,feedback FROM jobs").fetchone()) == (
            1,
            "not_interested",
        )
        assert db.execute("SELECT count(*) FROM evaluations").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM decisions").fetchone()[0] == 1
        assert db.execute("SELECT original FROM publication").fetchone()[0] is None
        assert not db.execute("PRAGMA foreign_key_check").fetchall()


def test_configuration_and_pilot_queries(tmp_path: Path) -> None:
    from job_scout.config import ConfigError, load_companies
    from job_scout.expansion.sources import config
    from job_scout.providers.smartrecruiters import QUERIES

    assert config(Path("examples/expansion.toml"))["queries"] == QUERIES
    cfg = tmp_path / "config.toml"
    entry = '[[companies]]\nprovider="smartrecruiters"\nboard_id="Lab"\nname="Lab"\n'
    cfg.write_text(entry)
    assert load_companies(cfg) == [BOARD]
    cfg.write_text(entry + entry.replace("Lab", "lab"))
    with pytest.raises(ConfigError, match="Duplicate"):
        load_companies(cfg)
