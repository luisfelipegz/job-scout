"""Synthetic employer records only. Never open the live tracker."""

import json
import sqlite3
from contextlib import closing
from dataclasses import replace
from datetime import date

import pytest

import employer_diagnostics as diag
from job_scout.employer_match import Confidence as C
from job_scout.employer_match import Posting, Vacancy, match
from lead_bank import HEADERS

q = Vacancy(
    "Lab Inc.",
    "ML Researcher",
    "New York",
    "https://linkedin.com/jobs/view/123",
    "linkedin",
    "alerts",
    "123",
)
job = Vacancy(
    "Lab",
    "ML Researcher",
    "New York, Chicago",
    "https://jobs.example.org/lab/jobs/123",
    "greenhouse",
    "lab",
    "123",
    "REQ-1",
)
p = Posting(
    "one",
    job,
    registered=True,
    official_url=True,
    description=True,
    observed="2026-12-23",
)


@pytest.mark.parametrize(
    "query",
    [
        replace(q, url=job.url + "?utm_source=alert"),
        replace(q, provider="greenhouse", board="lab"),
        replace(q, requisition="REQ-1"),
    ],
)
def test_independent_identity(query):
    result = match(query, [p], fresh_since=date(2026, 12, 20))
    assert result.classification == C.CONFIRMED
    assert result.reason == "verified identity and current description"


def test_names_are_not_verification():
    assert match(q, [p]).classification == C.STRONG
    assert (
        match(replace(q, provider="greenhouse", board="other"), [p]).classification
        == C.STRONG
    )
    assert match(q, [replace(p, job=q)]).classification != C.CONFIRMED
    assert match(job, [replace(p, registered=False)]).classification == C.AMBIGUOUS
    assert match(replace(q, location=""), [p]).classification == C.AMBIGUOUS
    assert match(replace(q, location="NYC"), [p]).classification == C.STRONG


@pytest.mark.parametrize(
    "company", ["", "Unknown", "Lab Talent", "Lab Recruiters", "Laboratory"]
)
def test_company_required(company):
    assert match(replace(q, company=company), [p]).classification == C.NONE


@pytest.mark.parametrize(
    "other",
    [
        "Senior ML Researcher",
        "Quantitative Researcher",
        "ML Researcher - PhD",
        "ML Researcher 2027",
        "ML Researcher Intern",
    ],
)
def test_qualifier_changes(other):
    different = replace(p, job=replace(job, title=other))
    assert match(q, [different]).classification == C.NONE
    assert match(job, [different]).classification == C.AMBIGUOUS


@pytest.mark.parametrize(
    "changes",
    [
        {"location": "London"},
        {"employment": "contract"},
        {"degree": "master"},
        {"published": "2025-01-01"},
        {"employer_id": "2"},
        {"requisition": "REQ-2"},
        {"external": "999"},
    ],
)
def test_conflicting_identity_or_qualifications(changes):
    base = replace(
        job,
        employment="full time",
        degree="phd",
        published="2026-01-01",
        employer_id="1",
    )
    r = match(base, [replace(p, job=replace(base, **changes))])
    assert r.classification == C.AMBIGUOUS and r.candidates[0].conflicts


def test_competing_requisitions_and_protected_history():
    other = Posting(
        "two",
        replace(
            job,
            external="345",
            requisition="REQ-2",
            url="https://jobs.example.org/lab/jobs/345",
            location="New York",
        ),
        registered=True,
        description=True,
        archived=True,
    )
    a = match(q, [p, other])
    assert a == match(q, [other, p])
    assert a.archived and not a.applied and a.classification == C.AMBIGUOUS
    r = match(job, [replace(p, applied=True)])
    assert r.applied and r.classification == C.CONFIRMED and "protected" in r.reason


def test_description_is_separate_from_identity():
    assert "unavailable" in match(job, [replace(p, description=False)]).reason
    assert "stale" in match(job, [p], fresh_since=date(2026, 12, 25)).reason
    assert "stale" in match(job, [replace(p, stale=True)]).reason
    assert "unverified" in match(job, [replace(p, observed="")]).reason


def test_degree_directory():
    proposal = replace(q, title="ML Researcher – Master's: 2027")
    refs = [Posting(d, replace(job, degree=d)) for d in ("phd", "master")]
    result = match(proposal, refs)
    assert result.classification == C.AMBIGUOUS
    assert [e.posting.ref for e in result.candidates if not e.conflicts] == ["master"]


def test_readonly_diagnostic(tmp_path, monkeypatch, capsys):
    web = tmp_path / "web"
    web.mkdir()
    wide = tmp_path / "wide"
    wide.mkdir()
    (wide / "New-Grad-Positions.json").write_text(
        json.dumps(
            [
                {
                    "company_name": "Lab",
                    "title": q.title,
                    "locations": ["NYC"],
                    "id": "copy",
                    "url": job.url,
                }
            ]
        )
    )

    def populate(file, sql, insert, values):
        with closing(sqlite3.connect(file)) as db, db:
            db.executescript(sql)
            db.executemany(insert, values)

    populate(
        web / "applications.sqlite3",
        "CREATE TABLE applications(identity,company,position,location,job_url,applied,cv,stage)",
        "INSERT INTO applications VALUES(1,'Elsewhere','Role','',?,'2026-01-01','','Applied')",
        [(job.url,)],
    )
    row = dict.fromkeys(HEADERS, "")
    row.update(
        {
            "Employer": q.company,
            "Job title": q.title,
            "Location": q.location,
            "Job Scout ID": "-1",
            "Application URL": q.url,
            "Evaluation": "preliminary",
            "Application queue": "Worth reviewing",
            "Lead status": "New",
            "Gmail alerts": "private text",
        }
    )
    populate(
        web / "leads.sqlite3",
        "CREATE TABLE leads(job_id,fields,application_ref)",
        "INSERT INTO leads VALUES(?,?,NULL)",
        [
            (-1, json.dumps(row)),
            (
                1,
                json.dumps(
                    row
                    | {
                        "Job Scout ID": "1",
                        "Application URL": job.url,
                        "Lead status": "Archived",
                    }
                ),
            ),
        ],
    )
    payload = {
        "source": job.provider,
        "board_id": job.board,
        "job_id": job.external,
        "title": job.title,
        "company": job.company,
        "location": job.location,
        "description": "private description",
        "url": job.url + "?utm_source=secret",
    }
    populate(
        tmp_path / "job-scout.sqlite3",
        """CREATE TABLE sources(source,board,employer,careers_url,mechanism);
    CREATE TABLE employers(id,official_name);
    CREATE TABLE aliases(name,employer);
    CREATE TABLE jobs(id,posting,last_seen,misses);
    INSERT INTO employers VALUES(1,'Lab');
    INSERT INTO sources VALUES('greenhouse','lab',1,'https://jobs.example.org/lab','public_board');""",
        "INSERT INTO jobs VALUES(1,?,'2026-12-23',0)",
        [(json.dumps(payload),)],
    )

    def snapshot():
        return {f: f.read_bytes() for f in tmp_path.rglob("*") if f.is_file()}

    before = snapshot()
    original = sqlite3.connect

    def connect(path, **kwargs):
        assert path.endswith("?mode=ro") and kwargs["uri"]
        return original(path, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", connect)
    counts, rows = diag.audit(tmp_path)
    result = rows[-1][1]
    assert counts == {"Review": 1} and len(result.candidates) == 1
    assert result.archived and result.applied and result.classification == C.STRONG
    monkeypatch.setattr(diag, "audit", lambda: (counts, rows))
    monkeypatch.setattr("sys.argv", ["diag", "--detailed"])
    diag.main()
    output = capsys.readouterr().out
    assert (
        "Strong candidate" in output
        and "private" not in output
        and "secret" not in output
    )
    assert before == snapshot()
