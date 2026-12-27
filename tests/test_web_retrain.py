"""All training, activation and feedback fixtures live under tmp_path."""

import fcntl
import json
import sqlite3
from contextlib import closing
from unittest.mock import patch

import pytest

pytest.importorskip("sklearn")
import numpy as np

import web_retrain as w
import web_shadow as shadow

BODY = (
    "Required: Python. "
    + "The position involves research and analysis of numerical data using scientific methods and programming. "
    * 3
)


@pytest.fixture
def db(tmp_path, monkeypatch):
    legacy = tmp_path / "job-scout.sqlite3"
    leads = tmp_path / "web/leads.sqlite3"
    leads.parent.mkdir()
    with closing(sqlite3.connect(legacy)) as d, d:
        d.executescript("""CREATE TABLE jobs(id,posting,source,board,external_id,canonical);
        CREATE TABLE skill_inventory(id TEXT PRIMARY KEY,name,family,current_level,confirmed,theory,theory_confirmed,evidence,notes);
        CREATE TABLE skill_history(skill,source);
        INSERT INTO skill_inventory VALUES('python','Python','ML','working',1,'advanced',1,'{}','');""")
        for i in range(40):
            d.execute(
                "INSERT INTO jobs VALUES(?,?,?,?,?,?)",
                (
                    i + 1,
                    json.dumps(
                        {
                            "company": "Demo",
                            "title": "Role",
                            "url": f"https://example.org/{i + 1}",
                            "description": BODY,
                        }
                    ),
                    "demo",
                    "board",
                    str(i + 1),
                    "unused",
                ),
            )
    with closing(sqlite3.connect(leads)) as d, d:
        d.execute("CREATE TABLE leads(job_id,fields)")
    monkeypatch.setattr(
        w.registry, "link", lambda db, persist: ({i: i for i in range(1, 41)}, [])
    )
    return legacy, leads


def put(leads, key, label, body=BODY, source=None):
    data = {
        "Job Scout ID": str(key),
        "Fit rating": label,
        "Feedback / Rejection Reason": "preserve",
        "Archive reason": "Other",
        "Employer": "Demo",
        "Job title": "Role",
        "Application URL": f"https://example.org/{key}",
        "Original description": body,
        "Description SHA-256": w.base.digest(body.encode()),
        "Source": "demo",
        "Source board ID": "board",
        "Source job ID": source or str(key),
    }
    with closing(sqlite3.connect(leads)) as d, d:
        d.execute("INSERT INTO leads VALUES(?,?)", (key, json.dumps(data)))


def test_join(db):
    legacy, leads = db
    for i, label in enumerate(("1/3 Skip", "2/3 Worth Reviewing", "3/3 Strong Fit"), 1):
        put(leads, -i, label)
    put(leads, 1, "1/3 Skip")
    put(leads, -4, "3/3 Strong Fit", source="1")
    put(leads, 2, "2/3 Worth Reviewing")
    put(leads, -5, "1/3 Skip", "")
    put(leads, -6, "Applied")
    put(leads, -7, "")
    put(leads, 3, "3/3 Strong Fit")
    old = [
        {"job": 1, "rating": 0, "source": "old"},
        {"job": 2, "rating": 2, "source": "old"},
    ]
    before = leads.read_bytes()
    jobs, excluded = w.collect(old, {3}, legacy, leads)
    assert sorted((j["job"], j["rating"]) for j in jobs) == [
        (-3, 3),
        (-2, 2),
        (-1, 1),
        (2, 2),
    ]
    assert [e["reason"] for e in excluded].count("conflict") == 4
    assert len(excluded) == 8
    assert before == leads.read_bytes()


def test_training_lifecycle(db, monkeypatch):
    legacy, leads = db
    root = legacy.parent
    monkeypatch.setattr(w.base, "ROOT", root)
    jobs = [
        {
            "job": i + 1,
            "source": "approved",
            "rating": i % 4,
            "description": BODY + str(i),
            "description_group": f"{i:08x}",
        }
        for i in range(40)
    ]
    put(leads, -1, "2/3 Worth Reviewing")
    before = [p.read_bytes() for p in db]
    folder = root / "training/technical-1" / w.base.DATA[:16]
    folder.mkdir(parents=True)
    (folder / "conflicts.jsonl").write_text("")
    raw = json.dumps(
        {"version": "support-1", "reviews": [], "results": []}, sort_keys=True
    )
    source = f"qualification/support-1/{w.base.digest(raw.encode())[:16]}/results.json"
    path = root / source
    path.parent.mkdir(parents=True)
    path.write_text(raw)
    path.with_name("review.md").write_text("")
    evidence = w.base.digest(path.read_bytes())
    monkeypatch.setattr(w.base, "load", lambda: (jobs, None, None))
    monkeypatch.setattr(
        w.base, "frozen", lambda *args: ({"sources": {source: evidence}}, None)
    )
    monkeypatch.setattr(
        w,
        "reference",
        lambda: {
            "fold": {i + 1: i % 5 for i in range(40)},
            "prediction": {i + 1: 1 for i in range(40)},
            "by_text": {j["description_group"]: i % 5 for i, j in enumerate(jobs)},
        },
    )
    net = w.nn.fit(
        np.random.default_rng(42).normal(size=(40, 12)),
        np.arange(40) % 4,
        w.nn.SEEDS[0],
    )
    m = {
        "columns": list(w.qa.DEFS),
        "features": w.nn.FEATURE,
        "network": net,
        "config": w.nn.PARAMS,
        "seed": w.nn.SEEDS[0],
        "evidence": evidence,
    }
    first = w.fingerprint(m)
    monkeypatch.setattr(shadow, "MODEL", first)
    initial = shadow.artifact(legacy, first)
    initial.parent.mkdir(parents=True)
    initial.write_bytes(w.final.encode(m))
    out = w.command(legacy, "train", "")
    assert out == w.command(legacy, "train", "")
    ref = out["ref"]
    assert out["ready"] and out["historical"] == 40 and out["new"] == 1
    assert shadow.state(legacy)["active"] == first
    with patch.object(w.os, "replace", side_effect=OSError), pytest.raises(OSError):
        w.command(legacy, "activate", ref)
    assert shadow.state(legacy)["active"] == first
    w.command(legacy, "activate", ref)
    candidate = shadow.model_path(legacy)
    assert candidate != initial and w.base.digest(candidate.read_bytes()) == ref
    prediction = json.loads(
        shadow.score(legacy, [{"description": BODY, "version": "fit-v3", "fit": 75}])[0]
    )
    assert prediction["fingerprint"] == ref and prediction["hybrid"] is not None
    w.command(legacy, "rollback", first)
    assert shadow.model_path(
        legacy
    ) == initial and initial.read_bytes() == w.final.encode(m)
    assert [p.read_bytes() for p in db] == before
    with closing(sqlite3.connect(root / "web/skill-overrides.sqlite3")) as d, d:
        d.executescript(
            "CREATE TABLE overrides(id,practical,theoretical); INSERT INTO overrides VALUES('python','basic','basic');"
        )
    assert w.final.current(legacy)["python"]["practical"] == "basic"
    with pytest.raises(ValueError, match="stale"):
        w.command(legacy, "activate", ref)
    candidate.write_bytes(b"{}")
    with pytest.raises(ValueError):
        w.command(legacy, "activate", ref)
    assert shadow.state(legacy)["active"] == first


def test_lock_and_failure(db):
    legacy, leads = db
    with leads.with_suffix(".discovery.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        for action in ("train", "activate", "rollback"):
            assert "error" in w.command(legacy, action, "")
    with patch.object(w, "train", side_effect=ValueError), pytest.raises(ValueError):
        w.command(legacy, "train", "")
    assert shadow.state(legacy)["active"] == shadow.MODEL


def test_exclude_preliminary_even_with_stale_body(db):
    legacy, leads = db
    put(leads, -1, "3/3 Strong Fit")
    with closing(sqlite3.connect(leads)) as conn, conn:
        conn.execute(
            """UPDATE leads SET fields=json_set(fields,'$.Evaluation','preliminary')"""
        )
    accepted, excluded = w.collect([], set(), legacy, leads)
    assert not accepted and excluded[0]["reason"] == "preliminary evaluation"


def test_inferred_employer_link_never_trains(db):
    legacy, leads = db
    put(leads, -1, "3/3 Strong Fit")
    with closing(sqlite3.connect(leads)) as d, d:
        d.execute(
            """UPDATE leads SET fields=json_set(fields,'$."Enrichment confidence"','high','$.Evaluation','full')"""
        )
    jobs, excluded = w.collect([], set(), legacy, leads)
    assert not jobs and excluded[0]["reason"] == "unconfirmed employer association"
    with closing(sqlite3.connect(leads)) as d, d:
        d.execute(
            """UPDATE leads SET fields=json_set(fields,'$."Enrichment confidence"','confirmed')"""
        )
    jobs, excluded = w.collect([], set(), legacy, leads)
    assert len(jobs) == 1 and not excluded
