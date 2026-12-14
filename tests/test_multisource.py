import sqlite3
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx
import pytest

from job_scout.expansion.identity import identify, merge
from job_scout.expansion.options import Access, eligibility, options
from job_scout.expansion.sources import (
    SCHEMA,
    SMART,
    Listing,
    Requests,
    adzuna,
    config,
    manual,
    normalize,
    smart,
)
from job_scout.locations import parse_geography
from job_scout.models import JobPosting
from job_scout.priority import Policy

PLAN = config(Path("examples/expansion.toml"))


@pytest.fixture
def db() -> sqlite3.Connection:
    db = sqlite3.connect(":memory:", check_same_thread=False)
    db.executescript(SCHEMA)
    return db


def test_pages(db: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("job_scout.expansion.sources.time.sleep", lambda _: None)

    def get(r: httpx.Request) -> httpx.Response:
        if "offset" in r.url.params:
            n = int(r.url.params["offset"])
            return httpx.Response(
                200,
                json={
                    "content": [{"name": "Data Scientist", "id": str(n + 1)}],
                    "totalFound": 2,
                    "offset": n,
                },
            )
        return httpx.Response(
            200,
            json={
                "id": r.url.path[-1],
                "name": "Data Scientist",
                "postingUrl": "https://example.com",
            },
        )

    opts = {**PLAN[SMART], "boards": ["A", "B"], "budget": 8}
    with httpx.Client(transport=httpx.MockTransport(get)) as client:
        for _ in range(2):
            smart(Requests(db, client, "day", SMART, opts), {**PLAN, SMART: opts})
    assert db.execute("select count(*) from attempts").fetchone()[0] == 8


@pytest.mark.parametrize(
    ("code", "count"), [(429, 2), (500, 2), (403, 1), (401, 1), (200, 1)]
)
def test_failure(
    db: sqlite3.Connection, code: int, count: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("job_scout.expansion.sources.time.sleep", lambda _: None)
    with httpx.Client(
        transport=httpx.MockTransport(lambda r: httpx.Response(code, json={}))
    ) as client:
        req = Requests(db, client, "day", SMART, {"interval": 1, "budget": 2})
        assert req.get("index", "https://example.com", {}) is None
        assert db.execute("select count(*) from attempts").fetchone()[0] == count
        assert not db.execute("select * from pages").fetchall()


def test_key(db: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ADZUNA_APP_ID", raising=False)
    with (
        httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(403))) as c,
        pytest.raises(ValueError),
    ):
        adzuna(Requests(db, c, "day", "adzuna", PLAN["adzuna"]), PLAN)


JOB = JobPosting(
    "ats",
    "example",
    "1",
    "Lab",
    "Physicist",
    "https://example.org/job/1",
    "NYC",
    "Python research",
    requisition_id="A",
)
ACCESS = Access(False, False, True, False, False)
POLICY = Policy(
    geography=parse_geography(
        {
            "geography": {
                "preferred": {
                    "NY": ["new york city", "new york"],
                    "IL": ["chicago"],
                    "CA": ["san francisco"],
                    "FL": ["miami"],
                },
                "less_preferred": {"TX": ["austin"]},
            },
        }
    )
)


@pytest.mark.parametrize(
    ("loc", "factor"),
    [
        ("NYC", 1),
        ("Austin, TX / New York, NY", 1),
        ("NYC / Austin, Texas", 1),
        ("Chicago, IL, Boston, MA", 1),
        ("Bay Area / Seattle", 1),
        ("Dallas, TX / Boston, MA", 0.7),
        ("Remote - US", 1),
        ("Remote - US, CA only", 0.4),
        ("London, UK / New York City", 1),
        ("???", 0.4),
        ("Washington, DC", 0.7),
        ("South Florida", 1),
        ("Chicagoland", 1),
        ("CA", 0.4),
    ],
)
def test_places(loc: str, factor: float) -> None:
    result = options(Listing(replace(JOB, location=loc), "active"), POLICY, ACCESS)
    assert result["factor"] == factor
    assert result["eligibility"] == "verify"


def test_restricted() -> None:
    row = Listing(
        JOB,
        "active",
        offices=("NYC", "Austin, TX"),
        restrictions=("US citizens only", "Accepts F-1 OPT"),
    )
    result = options(row, POLICY, ACCESS)
    assert result["factor"] == 0.5 and result["eligibility"] == "eligible"
    assert result["locations"][0]["access"] == "ineligible"
    assert (
        options(
            replace(row, restrictions=("US citizens only", "US citizenship required")),
            POLICY,
            ACCESS,
        )["best"]
        is None
    )


@pytest.mark.parametrize(
    ("phrase", "expected"),
    [
        ("US citizens only", "ineligible"),
        ("Requires U.S. citizenship", "ineligible"),
        ("US permanent residents only", "ineligible"),
        ("Active security clearance required", "ineligible"),
        ("No sponsorship available", "verify"),
        ("Accepts F-1 OPT", "eligible"),
        ("Accepts STEM OPT", "verify"),
        ("H-1B sponsorship available", "verify"),
        ("ITAR and export controls", "verify"),
        ("US citizenship is not required", "verify"),
        ("", "verify"),
        ("Must be authorized to work", "verify"),
        ("OPT accepted. No sponsorship available", "verify"),
        ("No OPT", "ineligible"),
    ],
)
def test_access(phrase: str, expected: str) -> None:
    assert eligibility(phrase, ACCESS)[0] == expected


def test_identities(db: sqlite3.Connection) -> None:
    row = Listing(JOB, "recent", original=JOB.url)
    assert identify(db, row, "1", "start", 32)[0] == 32
    other = replace(
        row,
        job=replace(
            JOB,
            source="portal",
            job_id="2",
            location="Chicago",
            url=JOB.url + "?utm_source=site",
        ),
    )
    assert identify(db, other, "1", "seen")[0] == 32
    assert set(merge(row, other).offices) == {"NYC", "Chicago"}
    assert (
        identify(
            db,
            replace(other, job=replace(other.job, url="https://example.org/changed")),
            "2",
            "seen",
        )[0]
        == 32
    )
    changes: list[dict[str, Any]] = [
        {"title": "Senior Physicist"},
        {"requisition_id": "B"},
        {"description": "Engineering and fabrication"},
    ]
    for n, fields in enumerate(changes):
        new = replace(JOB, job_id=str(n + 3), **fields)
        assert identify(db, replace(row, job=new), "1", "seen")[0] < 0
    uncertain = replace(
        JOB, job_id="6", url="https://example.org/job/6", requisition_id=None
    )
    assert identify(db, Listing(uncertain, "unverified"), "1", "seen")[1]
    assert not db.execute("pragma foreign_key_check").fetchall()


def test_detail() -> None:
    raw = {
        "id": "4",
        "company": {"name": "Lab", "identifier": "Lab"},
        "name": "Physicist",
        "postingUrl": JOB.url,
        "visibility": "PUBLIC",
        "active": True,
        "releasedDate": "2026-01-02T00:00:00Z",
        "location": {"city": "Chicago", "region": "IL", "country": "us"},
        "locations": [{"fullLocation": "NYC"}],
        "jobAd": {"sections": {"qualifications": {"text": "<b>Physics</b>"}}},
    }
    x = normalize(SMART, "Lab", raw)
    assert (
        x.status == "active" and x.job.published_at is None and x.release.endswith("Z")
    )
    assert len(x.offices) == 2 and x.job.description == "Physics"
    assert normalize(SMART, "Lab", {**raw, "active": False}).status == "closed"
    with pytest.raises(ValueError):
        normalize(SMART, "Lab", {**raw, "id": None})


def test_manual() -> None:
    assert (
        manual(
            {"id": "x", "company": "Lab", "url": JOB.url, "title": "Scientist"}
        ).status
        == "unverified"
    )
    with pytest.raises(ValueError):
        manual({"url": "file:///bad"})


def test_search(db: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("ADZUNA_APP_ID", "ADZUNA_APP_KEY"):
        monkeypatch.setenv(name, "dummy-value")
    monkeypatch.setattr("job_scout.expansion.sources.time.sleep", lambda _: None)
    raw = {
        "id": 1,
        "title": "Physicist",
        "redirect_url": JOB.url,
        "created": "2026-01-02T00:00:00Z",
        "company": {"display_name": "Lab"},
    }

    def get(r: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"count": 51, "results": [raw]})

    with httpx.Client(transport=httpx.MockTransport(get)) as c:
        adzuna(Requests(db, c, "day", "adzuna", {"budget": 3, "interval": 1}), PLAN)
    assert db.execute("select count(*) from pages").fetchone()[0] == 3
    assert "dummy-value" not in str(db.execute("select * from pages").fetchall())
    x = normalize("adzuna", "us", raw)
    assert x.status == "unverified" and x.indexed and not x.job.published_at


def test_stage_block() -> None:
    row = Listing(
        replace(JOB, title="Design Physicist - Active Security Clearance Required"),
        "active",
    )
    assert options(row, POLICY, ACCESS)["best"] is None
    assert (
        eligibility(
            "This position requires an active Department of Energy (DOE) Q-level clearance",
            ACCESS,
        )[0]
        == "ineligible"
    )
    assert eligibility("Security clearance none required. ITAR", ACCESS)[0] == "verify"


def test_pilot_integration(
    db: sqlite3.Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json

    from job_scout.expansion.cli import analyze
    from job_scout.expansion.sources import ROOT

    profile = Path("examples/profile.example.toml").read_bytes()
    monkeypatch.chdir(tmp_path)
    ROOT.mkdir(parents=True)
    Path("private/profile.toml").write_bytes(profile)
    Path("private/search.toml").write_text("[search]")
    live = sqlite3.connect(":memory:")
    live.row_factory = sqlite3.Row
    live.executescript(
        "CREATE TABLE jobs(id,last_seen,misses,posting,assessment,queue,application);CREATE TABLE sheet_sync(state);CREATE TABLE publication(job,original,confidence);PRAGMA query_only=ON;"
    )
    raw = {
        "id": "123",
        "company": {"name": "Lab", "identifier": "Lab"},
        "name": "Machine Learning Research Scientist",
        "postingUrl": JOB.url,
        "visibility": "PUBLIC",
        "active": True,
        "location": {"fullLocation": "Chicago, IL, United States"},
        "jobAd": {
            "sections": {
                "qualifications": {
                    "text": "Machine learning, statistics and research with NumPy and Python."
                }
            }
        },
    }
    day = "2026-01-02"
    db.execute(
        "insert into pages values(?,?,?,?,?)",
        (day, SMART, "detail/Lab/123", json.dumps(raw), day),
    )
    db.commit()
    first = analyze(db, live, PLAN, day, False)
    worksheet = ROOT / day / "review.csv"
    assert worksheet.exists()
    assert "priority" not in (ROOT / day / "review.md").read_text()
    worksheet.write_text("manual edits")
    second = analyze(db, live, PLAN, day, True)
    assert first["after"] == second["after"]
    assert first["rows"][0]["queue"] == second["rows"][0]["queue"]
    assert second["rows"][0]["shadow"].keys() == {"B", "C"}
    from unittest.mock import patch

    from job_scout.daily import Settings

    saved = (ROOT / day / "report.json").read_bytes()
    with patch.object(
        Settings, "assess", side_effect=AssertionError("unchanged pilot")
    ):
        replay = analyze(db, live, PLAN, day, True, legacy_review=False)
    assert replay["rows"][0]["specialist_trial"] == list(
        second["rows"][0]["specialist_trial"]
    )
    assert saved == (ROOT / day / "report.json").read_bytes()
    assert not (ROOT / day / "lifecycle" / "review.csv").exists()
    assert worksheet.read_text() == "manual edits"
    assert db.execute("select count(*) from observations").fetchone()[0] == 1
    assert live.total_changes == 0

    # A later production import must not create a second pilot identity.
    import argparse
    from dataclasses import asdict

    from job_scout.daily import load_settings

    live.execute("PRAGMA query_only=OFF")
    job = normalize(SMART, "Lab", raw).job

    settings = load_settings(
        argparse.Namespace(
            profile=Path("private/profile.toml"),
            search=Path("private/search.toml"),
            priority=None,
        )
    )
    assessed = settings.assess(job)
    live.execute(
        "INSERT INTO jobs VALUES(7,?,0,?,?,?, 'none')",
        (
            day,
            json.dumps(asdict(job)),
            json.dumps(
                {"priority": asdict(assessed.priority), "fit": asdict(assessed.fit)}
            ),
            assessed.queue,
        ),
    )
    live.execute("PRAGMA query_only=ON")
    result = analyze(db, live, PLAN, day, False, legacy_review=False)
    assert result["added"]["n"] == 0 and result["after"]["n"] == 1
    assert result["health"][SMART]["duplicates"] == 1
    assert (
        db.execute("SELECT job FROM observations WHERE external='123'").fetchone()[0]
        < 0
    )


def test_diversify() -> None:
    from job_scout.expansion.analysis import rank

    rows: list[dict[str, Any]] = [
        {
            "id": i,
            "fit": 85,
            "priority": 95 - i,
            "primary": "ml" if i < 4 else "physics",
            "actionable": True,
        }
        for i in range(6)
    ]
    rows.append({**rows[0], "id": 7, "priority": 99, "actionable": False})
    assert rank(rows, "priority")[1]["id"] == 1
    assert rank(rows, "diverse")[2]["primary"] == "physics"
    assert all(r["actionable"] for r in rank(rows, "diverse"))


def test_limit_then_recovery(
    db: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    waits: list[float] = []
    monkeypatch.setattr("job_scout.expansion.sources.time.sleep", waits.append)
    responses = iter(
        [
            httpx.Response(429, headers={"Retry-After": "3"}),
            httpx.Response(200, json={"offset": 0, "totalFound": 0, "content": []}),
        ]
    )
    with httpx.Client(
        transport=httpx.MockTransport(lambda r: next(responses))
    ) as client:
        req = Requests(db, client, "day", SMART, {"budget": 2, "interval": 1})
        assert req.get("index/board/0", "https://example.org", {}) is not None
    assert waits[1] > 2
    assert db.execute("select status from attempts").fetchall() == [("429",), ("200",)]


def test_office_evidence() -> None:
    obj = {
        "company": {"name": "Lab", "identifier": "Lab"},
        "id": 123,
        "name": "Research",
        "postingUrl": JOB.url,
        "visibility": "PUBLIC",
        "active": True,
        "offices": [
            {"fullLocation": "NYC", "workAuthorization": "US citizens only"},
            {"fullLocation": "Austin, TX", "workAuthorization": "Accepts F-1 OPT"},
        ],
    }
    assert options(normalize(SMART, "Lab", obj), POLICY, ACCESS)["factor"] == 0.5


def test_aggregator_links_and_reposts(db: sqlite3.Connection) -> None:
    ats = Listing(JOB, "active", original=JOB.url)
    first = identify(db, ats, "day1", "start")[0]
    for source in ("one", "two"):
        syndicated = replace(
            JOB,
            source=source,
            requisition_id=None,
            description=None,
            url=JOB.url + "?utm_campaign=1",
        )
        assert (
            identify(db, Listing(syndicated, "unverified"), "day2", "later")[0] == first
        )
    repost = replace(
        ats,
        job=replace(JOB, job_id="new", url=JOB.url + "-reposted"),
        release="2026-02-10",
    )
    assert identify(db, repost, "day3", "last")[0] == first
    assert db.execute("select count(*) from observations").fetchone()[0] == 4
    assert db.execute("select count(*) from identities").fetchone()[0] == 1


@pytest.mark.parametrize(
    "body",
    [
        "PhD (+6 yr experience)",
        "6+ years with a PhD",
        "PhD with typically 6+ years of experience",
        "6+ (PhD) years of industry experience",
    ],
)
def test_advanced(body: str) -> None:
    from job_scout.expansion.analysis import advanced_role

    assert advanced_role("Principal Scientist", body, 6)
    assert not advanced_role(
        "Principal Scientist", "10 years since founding. PhD accepted.", 6
    )
    assert not advanced_role("Postdoc", "Received PhD within 6 years.", 6)
