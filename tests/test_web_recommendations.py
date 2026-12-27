"""Synthetic evidence and disposable Web snapshots only."""

import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

pytest.importorskip("sklearn")
import training_qualifications as qa
import web_recommendations as rec
from application_bank import SCHEMA
from lead_bank import HEADERS

EMPTY = qa.links({"reviews": [], "results": []})


def skill(key: str, p: str = "none", t: str = "none") -> rec.Row:
    return {
        "name": key,
        "practical": p,
        "theoretical": t,
        "practical_confirmed": True,
        "theoretical_confirmed": True,
    }


def test_counts_and_order() -> None:
    skills = {k: skill(k) for k in ("cuda", "sql", "python")}
    jobs = {
        1: ("Applied", "Required: CUDA. Required: CUDA."),
        2: ("Priority", "Required: SQL."),
        3: ("Review", "Preferred: CUDA. Required: Python."),
    }
    rows = rec.rank(jobs, skills, EMPTY)
    assert [r["Skill"] for r in rows] == ["CUDA", "SQL", "Python"]
    assert rows[0] == {
        "Skill": "CUDA",
        "Jobs": 2,
        "Required": 1,
        "Practical": "None",
        "Action": "Acquire",
    }
    assert rows == rec.rank(dict(reversed(list(jobs.items()))), skills, EMPTY)
    assert rec.rank({}, skills, EMPTY) == []


def test_alternatives_and_context() -> None:
    skills = {"cuda": skill("cuda"), "python": skill("python", "working", "working")}
    assert rec.rank({1: ("Applied", "Required: CUDA or Python.")}, skills, EMPTY) == []
    assert rec.rank({1: ("Review", "CUDA is not required.")}, skills, EMPTY) == []
    skills["python"] = skill("python")
    result = rec.rank({1: ("Priority", "Required: CUDA or Python.")}, skills, EMPTY)
    assert len(result) == 2
    assert all(r["Required"] == 0 and r["Action"] == "Review" for r in result)


def test_dimensions_and_uncertainty() -> None:
    skills = {"python": skill("python", "basic", "advanced")}
    jobs = {1: ("Applied", "Required: advanced practical Python.")}
    assert rec.rank(jobs, skills, EMPTY)[0]["Action"] == "Improve"
    assert (
        rec.rank(
            {1: ("Review", "Required: theoretical knowledge of Python.")}, skills, EMPTY
        )
        == []
    )
    assert (
        rec.rank(
            {1: ("Review", "Required: advanced proficiency in Python.")}, skills, EMPTY
        )[0]["Action"]
        == "Review"
    )
    skills["python"]["practical_confirmed"] = False
    row = rec.rank(jobs, skills, EMPTY)[0]
    assert row["Action"] == "Review" and row["Practical"] == "Unknown"
    assert rec.rank(jobs, {}, EMPTY) == []


def test_direct_evidence_and_transfer() -> None:
    job = {1: ("Applied", "Required: CUDA.")}
    skills = {"cuda": skill("cuda")}
    assert rec.rank(job, skills, EMPTY | {"direct": {"cuda"}})[0]["Action"] == "Review"
    assert (
        rec.rank(job, skills, EMPTY | {"transferable": {"cuda"}})[0]["Action"]
        == "Acquire"
    )
    assert (
        rec.rank({1: ("Applied", "Experience with CUDA.")}, skills, EMPTY)[0]["Action"]
        == "Review"
    )


def test_read_only_posting_selection(tmp_path: Path) -> None:
    legacy, apps, leads = [tmp_path / f"{n}.db" for n in range(3)]
    body = (
        "Required: CUDA. "
        + "Build and evaluate simulation tools for complex experimental systems. " * 4
    )
    with closing(sqlite3.connect(legacy)) as db, db:
        db.executescript("""
        CREATE TABLE sources(source,board,employer);
        INSERT INTO sources VALUES('lever','acme',1);
        CREATE TABLE jobs(id,source,board,canonical,posting);
        CREATE TABLE historical_apps(identity,job,status);
        INSERT INTO historical_apps VALUES ('old',2,'verified');
        """)
        for key in (1, 2, 3):
            posting = {
                "title": "Role",
                "company": "Acme",
                "description": body if key != 3 else "",
            }
            db.execute(
                "INSERT INTO jobs VALUES(?,'lever','acme',?,?)",
                (key, f"example.org/{key}?", json.dumps(posting)),
            )
    with closing(sqlite3.connect(apps)) as db, db:
        db.execute(SCHEMA)
        for app_id in ("old", "1", "3", "missing"):
            db.execute(
                "INSERT INTO applications VALUES(?,'Acme','Role','',?,'2026-01-01','','Rejected')",
                (app_id, f"https://example.org/{app_id}?ref=email"),
            )
    with closing(sqlite3.connect(leads)) as db, db:
        db.execute("CREATE TABLE leads(job_id,fields,application_ref)")
        for key in (1, -1, -2, -3, -4):
            fields = dict.fromkeys(HEADERS, "") | {
                "Employer": "Acme",
                "Job title": "Role" if key == 1 else f"Role {key}",
                "Job Scout ID": str(key),
                "Lead status": "New",
                "Application queue": "Worth reviewing"
                if key == -1
                else "High priority",
                "Application URL": f"https://example.org/{key}",
                "Original description": body,
                "Description SHA-256": hashlib.sha256(body.encode()).hexdigest()
                if key != -3
                else "bad",
                "Archive reason": "Other" if key == -2 else "",
            }
            db.execute("INSERT INTO leads VALUES(?,?,NULL)", (key, json.dumps(fields)))
    paths = (legacy, apps, leads)
    before = [p.read_bytes() for p in paths]
    jobs, missing = rec.select_jobs(*paths)
    assert jobs == {
        1: ("Applied", body),
        2: ("Applied", body),
        -1: ("Review", body),
        -4: ("Priority", body),
    }
    assert missing == {"Applied": 2, "Priority": 1}
    assert before == [p.read_bytes() for p in paths]


def test_domain_context_is_not_a_confirmed_gap() -> None:
    skills = {"robotics": skill("robotics")}
    for body in (
        "Preferred: Embodied AI for robotics.",
        "Preferred: Industry exposure: Prior internship experience within advanced robotics labs.",
    ):
        rows = rec.rank({1: ("Applied", body)}, skills, EMPTY)
        assert all(row["Action"] == "Review" for row in rows)
