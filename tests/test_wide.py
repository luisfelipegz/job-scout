import gzip
import json
import sqlite3
import time
from dataclasses import asdict, replace
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from job_scout import daily, registry, storage
from job_scout.config import Company, load_companies
from job_scout.expansion.boards import append, cached, identity, scope, select
from job_scout.expansion.directory import merge
from job_scout.expansion.intake import candidates, resolve
from job_scout.models import FetchResult, JobPosting
from job_scout.providers import recruitee, workable
from job_scout.providers.common import DailyClient, request


@pytest.mark.parametrize(
    "url",
    [
        "http://jobs.lever.co/a",
        "https://jobs.lever.co@x.co/a",
        "https://jobs.lever.co.evil/a",
        "https://jobs.lever.co/..",
        "https://apply.workable.com/j/id",
        "https://jobs.ashbyhq.com/../a",
        "https://jobs.lever.co/a%2Fb",
    ],
)
def test_untrusted_import(url: str) -> None:
    assert resolve(url) is None


def test_workable() -> None:
    c = Company("Demo", "demo", "workable")
    first = {
        "shortcode": "ABC",
        "url": "https://apply.workable.com/j/ABC",
        "title": "Research Engineer",
        "city": "Chicago",
        "state": "IL",
        "description": "<p>Build instrumentation</p>",
    }
    data: dict[str, object] = {
        "name": "Demo",
        "jobs": [first, dict(first, city="Boise", state="ID")],
    }
    with httpx.Client(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, json=data))
    ) as client:
        result = workable.fetch_jobs(c, client)
        assert result.status == "complete" and result.received_count == 1
        assert result.jobs[0].location == "Chicago, IL; Boise, ID"
        assert result.jobs[0].description == "Build instrumentation"
        assert workable.fetch_jobs(c, client) == result
        first.update(title="Other")
        assert workable.fetch_jobs(c, client).status == "failed"
        data.update(jobs=[first], next=True)
        assert workable.fetch_jobs(c, client).status == "partial"


def test_public_xml() -> None:
    c = Company("Demo", "demo", "recruitee")
    xml = b"<hash><offers><offer><id>7</id><title>Researcher</title><status>published</status><careers-url>https://demo.recruitee.com/o/r</careers-url><description>&lt;p&gt;Test&lt;/p&gt;</description><requirements>Physics</requirements><remote>true</remote></offer></offers></hash>"
    with httpx.Client(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, content=xml))
    ) as client:
        result = recruitee.fetch_jobs(c, client)
        assert (
            result.jobs[0].description == "Test Physics"
            and result.jobs[0].workplace_type == "remote"
        )
        xml = b"<!DOCTYPE hash><hash><offers/></hash>"
        assert recruitee.fetch_jobs(c, client).status == "failed"
        xml = b"<hash><offers><offer/></offers></hash>"
        assert recruitee.fetch_jobs(c, client).status == "partial"


def test_verified_cache_and_aliases(tmp_path: Path) -> None:
    source = tmp_path / "alerts.csv"
    source.write_text(
        "company,title,url,application_url\nExample,Research,https://example.org/alert,https://jobs.lever.co/example/12\nDemo,Test,https://example.org/alert2,\n"
    )
    merge([source], tmp_path)
    assert "alert2" in (tmp_path / "unresolved.json").read_text()
    rows = candidates([source])
    config = tmp_path / "config.toml"
    config.write_text(
        '[[companies]]\nname="Original"\nboard_id="old"\nprovider="lever"\n'
    )
    job = JobPosting(
        "lever",
        "example",
        "12",
        "Example",
        "Researcher",
        "https://jobs.lever.co/example/12",
        "Fargo, ND",
    )
    feed = FetchResult((job,), "complete", 1, 0)
    c = Company("Example", "example", "lever", focused=True)
    data = {"company": asdict(c), "at": time.time(), "feed": asdict(feed)}

    def write() -> None:
        with gzip.open(tmp_path / "lever:example.json.gz", "wt") as f:
            json.dump(data, f, default=str)

    write()
    assert select(rows, config, tmp_path) == [c]
    assert list(cached([c], tmp_path)) == [(c, feed)]
    append(config, [c])
    assert load_companies(config)[-1] == c
    assert select(rows, config, tmp_path) == []
    r = rows["lever:example"]
    assert identity(dict(r, names=["A", "B"]), feed)[0] == "conflicting names"
    assert identity(r, replace(feed, jobs=(job, job)))[0] == "duplicate ids"
    assert identity(r, replace(feed, status="partial"))[0] != "verified"
    data["at"] = 0
    write()
    with pytest.raises(ValueError):
        list(cached([c], tmp_path))


def test_scope_keeps_changed_title_and_failures() -> None:
    c = Company("Demo", "demo", "ashby", focused=True, tracked_ids=frozenset({"1"}))
    j = JobPosting("ashby", "demo", "1", "Demo", "Operations", "https://example.org/1")
    jobs = (
        j,
        replace(j, job_id="2"),
        replace(j, job_id="3", title="Research Engineer", location="Juneau, AK"),
    )
    f = FetchResult(jobs, "partial", 4, 1, ("invalid",))
    assert scope(c, f) == replace(f, jobs=(j, jobs[2]), received_count=3)
    assert scope(replace(c, focused=False), f) == f


def test_conditional_feed(tmp_path: Path) -> None:
    def serve(req: httpx.Request) -> httpx.Response:
        if "if-none-match" in req.headers:
            assert req.headers["if-none-match"] == '"v1"'
            return httpx.Response(304)
        return httpx.Response(200, headers={"etag": '"v1"'}, json={"id": 1})

    with DailyClient(transport=httpx.MockTransport(serve)) as client:
        client.cache = tmp_path
        for _ in range(2):
            assert request(client, "https://example.org/feed") == {"id": 1}
        cache = next(tmp_path.glob("*.gz"))
        cache.write_bytes(b"corrupt")
        assert request(client, "https://example.org/feed") == {"id": 1}


def test_health_schedule() -> None:
    db = sqlite3.connect(":memory:")
    db.executescript(storage.SCHEMA + registry.SCHEMA)
    db.execute(
        "INSERT INTO runs(id,started,mode) VALUES(1,'2026-01-01T00:00:00+00:00','daily')"
    )
    db.execute("INSERT INTO scans VALUES(1,'lever','demo','complete',0,0,'')")
    c = Company("Demo", "demo", "lever", focused=True)
    assert daily.due(db, [c], datetime(2026, 1, 2, tzinfo=UTC)) == []
    assert daily.due(db, [c], datetime(2026, 1, 4, tzinfo=UTC)) == [c]
    db.close()


def test_diagnostic_ids_preserved() -> None:
    from job_scout.expansion.coverage import referral_key

    assert referral_key("jobs.ashbyhq.com/DEMO/ABC?") == "jobs.ashbyhq.com/demo/ABC?"
    assert (
        referral_key("www.example.org/Case?gh_jid=42") == "example.org/Case?gh_jid=42"
    )
    c = Company("Demo", "demo", "lever", focused=True)
    assert scope(c, FetchResult((), "complete", 2, 0)).status == "partial"


def test_occupation_diagnostic() -> None:
    from job_scout.expansion.coverage import targeted

    assert targeted("Quantum Research Engineer", "We collaborate with interns")
    assert not targeted("Medical research participant", "")
    assert not targeted("Data Scientist - Research Participants", "")
    assert not targeted("Research Engineer", "Type of participation: task-based")
