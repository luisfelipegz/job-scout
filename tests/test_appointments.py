"""Offline appointment preference and independent worksheet regressions."""

import csv
import json
import sqlite3
from dataclasses import asdict, replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from job_scout import freshness
from job_scout.appointments import appointment
from job_scout.config import ConfigError
from job_scout.daily import Settings, listings
from job_scout.expansion.analysis import metrics, sample
from job_scout.expansion.options import Access
from job_scout.expansion.review import filtered
from job_scout.expansion.sources import SCHEMA, Listing
from job_scout.models import JobPosting
from job_scout.preferences import Search, load_search
from job_scout.priority import Policy
from job_scout.profile import load_profile
from job_scout.views import select

SEARCH = Search(
    exclude_institutional_postdocs=True,
    national_labs=("nlx",),
    academic_employers=("example academy",),
    industry_employers=("device labs",),
)
JOB = JobPosting(
    "lever",
    "lab",
    "1",
    "Example University",
    "Postdoctoral Researcher",
    "https://example.org/1",
    "Chicago, IL",
    "PhD. Research in machine learning, optimization, data analysis. Python, SQL, NumPy and PyTorch.",
)
NOW = datetime(2026, 1, 1, tzinfo=UTC)


@pytest.mark.parametrize(
    ("company", "title", "body", "expected"),
    [
        ("Example University", "Postdoctoral Fellow", "", "exclude"),
        ("Example Academy", "Post-doc", "", "exclude"),
        ("Sample National Laboratory", "Postdoctoral Associate", "", "exclude"),
        (
            "NLX",
            "Research Fellow",
            "This appointment is a postdoctoral fellowship.",
            "exclude",
        ),
        (
            "Example University",
            "Research Scientist",
            "We are seeking a postdoctoral researcher.",
            "exclude",
        ),
        ("Device Labs", "Postdoctoral Researcher", "", "allow"),
        ("Synthetic Inc.", "Postdoc", "", "allow"),
        (
            "Example University",
            "Research Scientist",
            "Postdoctoral experience preferred.",
            "allow",
        ),
        ("NLX", "Research Engineer", "Mentor postdoctoral associates.", "allow"),
        (
            "Sample National Laboratory",
            "Staff Scientist",
            "Two years of postdoc experience.",
            "allow",
        ),
        (
            "Example University",
            "Director for Postdoctoral Affairs",
            "Seeking a Director for Postdoctoral Affairs.",
            "allow",
        ),
        ("Example University", "Research Fellow", "", "verify"),
        ("Unspecified Institute", "Postdoctoral Researcher", "", "verify"),
        (
            "NLX",
            "Staff Scientist",
            "This position is a postdoctoral appointment.",
            "verify",
        ),
        ("NLX", "Postdoctoral Associate", "This role is permanent.", "verify"),
        ("Device Labs", "Research Scientist", "", "allow"),
        ("Example University", "Non-postdoctoral research associate", "", "allow"),
    ],
)
def test_evidence(company: str, title: str, body: str, expected: str) -> None:
    job = replace(JOB, company=company, title=title, description=body)
    assert appointment(job, SEARCH).action == expected
    assert appointment(job, Search()).action == "allow"


def test_toml(tmp_path: Path) -> None:
    path = tmp_path / "search.toml"
    path.write_text(
        '[search]\nexclude_institutional_postdocs = true\nnational_labs = ["NlX"]'
    )
    assert (
        appointment(replace(JOB, company="NLX"), load_search(path)).action == "exclude"
    )
    for extra in ('industry_employers = ["NLX"]', "unknown = true"):
        path.write_text(path.read_text() + "\n" + extra)
        with pytest.raises(ConfigError):
            load_search(path)
    path.write_text('[search]\nexclude_institutional_postdocs = "yes"')
    with pytest.raises(ConfigError):
        load_search(path)


def test_scoring_and_cached_view() -> None:
    settings = Settings(
        load_profile(Path("examples/profile.example.toml")), SEARCH, Policy(), "test"
    )
    v = settings.assess(JOB)
    before = replace(settings, search=Search()).assess(JOB)
    assert (
        v.fit == before.fit
        and v.fit.score is not None
        and v.priority == before.priority
    )
    assert v.queue == "audit" and v.decision.exclusions
    assert not select([v], "application", settings.policy)
    assert select([v], "audit", settings.policy) == [v]
    decision = settings.assess(replace(JOB, company="Unknown"))
    assert decision.queue == "review" and "Verify appointment" in decision.reason
    scoring = {
        "queue": "priority",
        "priority": asdict(v.priority),
        "fit": asdict(v.fit),
    }
    row = metrics(
        -1, Listing(JOB, "active"), scoring, settings, Access(), NOW, None, "unknown"
    )
    assert not row["actionable"] and row["queue"] == "audit" and sample([row]) == []
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript(
        "CREATE TABLE jobs(id,posting,assessment,queue,misses); CREATE TABLE publication(job,original,confidence,provenance,last_published);"
    )
    db.execute(
        "INSERT INTO jobs VALUES(1,?,?,'priority',0)",
        (json.dumps(asdict(JOB)), json.dumps({**scoring, "reason": "eligible"})),
    )
    db.execute(
        "INSERT INTO publication VALUES(1,?,'high','employer',NULL)", (NOW.isoformat(),)
    )
    assert not listings(db, {1: "cached"}, freshness.DEFAULT, NOW, SEARCH)
    db.execute(
        "UPDATE jobs SET posting=?",
        (json.dumps(asdict(replace(JOB, company="Unknown"))),),
    )
    assert (
        listings(db, {1: "cached"}, freshness.DEFAULT, NOW, SEARCH)[0].queue == "review"
    )


def test_independent_archive(tmp_path: Path) -> None:
    db = sqlite3.connect(":memory:")
    db.executescript(SCHEMA)
    folder = tmp_path / "2026-01-01"
    folder.mkdir()
    rows = []
    for key, company in [
        (-1, "Example University"),
        (-2, "Device Labs"),
        (-3, "Device Labs"),
    ]:
        job = replace(JOB, company=company, url=f"https://example.org/{key}")
        db.execute(
            "INSERT INTO observations VALUES(?,?,?,?,?,?,?)",
            (
                folder.name,
                "lever",
                "lab",
                str(key),
                key,
                json.dumps({"job": asdict(job)}),
                "now",
            ),
        )
        rows.append(
            {
                "id": key,
                "availability": "active",
                "company": company,
                "title": job.title,
                "url": job.url,
                "access": "verify",
                "description": True,
                "verified": True,
                "contract": False,
                "areas": ["ml"],
                "fit": 81.23,
            }
        )
    (folder / "report.json").write_text(json.dumps({"rows": rows}))
    (folder / "review.csv").write_text("pilot_id\nH1\nH2\n")
    (folder / "review.md").write_text("original text")
    before = {p: p.read_bytes() for p in folder.iterdir()}
    db.execute("PRAGMA query_only=ON")
    filtered(db, folder, SEARCH)
    out = folder / "preference-filtered"
    with (out / "review.csv").open() as f:
        labels = list(csv.DictReader(f))
    assert {r["pilot_id"] for r in labels} == {"H2", "H3"}
    assert all(not r["technical_grade"] for r in labels)
    doc = (out / "review.md").read_text()
    assert "81.23" not in doc and "Example University" not in doc
    assert "academic postdoc" in (out / "exclusions.csv").read_text()
    (out / "review.csv").write_text(
        "pilot_id,notes\nH2,manual\nH3,manual\n"
        if labels[0]["pilot_id"] == "H2"
        else "pilot_id,notes\nH3,manual\nH2,manual\n"
    )
    filtered(db, folder, SEARCH)
    assert "manual" in (out / "review.csv").read_text()
    assert all(path.read_bytes() == content for path, content in before.items())
