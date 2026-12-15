"""Fictional inventory and stored production snapshots."""

import json
from pathlib import Path

import pytest

from job_scout import accessibility as a
from job_scout import storage
from job_scout.__main__ import main
from job_scout.calibration.specialist import shadow
from job_scout.daily import Settings
from job_scout.models import JobPosting
from job_scout.preferences import Search
from job_scout.priority import Policy
from job_scout.profile import load_profile
from job_scout.skills import inventory as inv
from job_scout.skills.market import Snapshot


@pytest.mark.parametrize(
    "text,skill,dimension,level,status",
    [
        (
            "basic practical experience with Python",
            "python",
            "practical",
            "basic",
            "satisfied",
        ),
        (
            "expert theoretical knowledge of Python",
            "python",
            "theoretical",
            "expert",
            "gap",
        ),
        (
            "working hands-on experience in SQL",
            "sql",
            "practical",
            "working",
            "unknown",
        ),
        (
            "basic practical experience with Docker",
            "docker",
            "practical",
            "basic",
            "gap",
        ),
        ("experience with Python", "python", "practical", None, "ambiguous"),
        ("advanced Python", "python", None, "advanced", "ambiguous"),
        (
            "working knowledge of Python Experience developing systems",
            "python",
            None,
            "working",
            "ambiguous",
        ),
        (
            "basic practical feature engineering",
            "feature engineering",
            "practical",
            "basic",
            "satisfied",
        ),
        (
            "advanced practical experience with Monte Carlo option pricing",
            "monte carlo option pricing",
            "practical",
            "advanced",
            "unknown",
        ),
        (
            "working practical distributed computing",
            "distributed computing",
            "practical",
            "working",
            "gap",
        ),
        (
            "basic practical cloud computing",
            "cloud computing",
            "practical",
            "basic",
            "gap",
        ),
        (
            "experience with distributed/cloud computing",
            None,
            "practical",
            None,
            "unresolved",
        ),
        ("experience with transformers", None, "practical", None, "unresolved"),
        (
            "basic hands-on experience with C++ and C plus plus",
            "c++",
            "practical",
            "basic",
            "unknown",
        ),
    ],
)
def test_comparison(
    text: str, skill: str | None, dimension: str | None, level: str | None, status: str
) -> None:
    known = {
        "python": a.Rating("working", "advanced"),
        "sql": a.Rating(theoretical="expert"),
        "docker": a.Rating("none"),
        "distributed computing": a.Rating("basic"),
        "cloud computing": a.Rating("none"),
        "feature engineering": a.Rating("working"),
        "distributed/cloud computing": a.Rating("expert"),
        "monte carlo": a.Rating("expert"),
    }
    (r,) = a.requirements(9, "Required: " + text + ".", known)
    assert (r.skill, r.dimension, r.threshold, r.status) == (
        skill,
        dimension,
        level,
        status,
    )
    assert r.job_id == 9 and r.importance == "required"


def test_aliases_and_dimensions() -> None:
    rows = a.requirements(
        2,
        "Required: basic practical transformer models. Experience with transformers for NLP. Preferred: expert theoretical knowledge of transformer models.",
        {"transformer models": a.Rating("working", "basic")},
    )
    assert [
        (r.importance, r.status) for r in rows if r.skill == "transformer models"
    ] == [("required", "satisfied"), ("preferred", "gap")]
    for phrase, expected in [
        ("vision transformers", "transformer models"),
        ("power transformers", None),
        ("Hugging Face transformers for NLP", None),
    ]:
        found = a.requirements(2, "Required: experience with " + phrase + ".", {})
        assert any(
            r.evidence.term == "transformers" and r.skill == expected for r in found
        )


def test_experience_and_credentials_are_review_only() -> None:
    checks = a.constraints(
        "Required: PhD. Must have 5 years of industry experience and people management experience. Active security clearance required.",
        {},
    )
    assert all(c.status == "review" for c in checks)
    assert {
        "credential",
        "leadership",
        "professional experience",
        "domain experience",
        "authorization",
    } <= {c.rule for c in checks}
    assert not a.constraints("Research engineering.", {})


INTRO = "Our group studies the response of detectors under varying conditions and shares its findings with colleagues in the wider community. Members work together to design experiments and document their results. "


def test_read_only_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    profile = load_profile(Path("examples/profile.example.toml"))
    settings = Settings(profile, Search(), Policy(), "fixture")
    monkeypatch.chdir(tmp_path)
    job = JobPosting(
        "lever",
        "example",
        "one",
        "Example",
        "Research Engineer",
        "https://example.org",
        description=INTRO
        + "Required: basic practical Python. Preferred: expert practical Docker.",
    )

    def results() -> tuple[object, ...]:
        o = settings.assess(job)
        return o, shadow(job.description or "", profile, o.fit.score)

    before = results()
    with storage.database(create=True) as db:
        db.execute("insert into runs(started,mode) values('2026-01-01','daily')")
        storage.record(db, 1, job, None, settings.assess(job), "fixture", "hash")
    with inv.connection(write=True, init=True, granular=True) as db:
        inv.refresh(db, profile, {}, [], Snapshot("run 1", 0, []))
        inv.edit(db, "python", "working", confirm=True)
        inv.edit(db, "docker", "none", confirm=True)
        inv.edit(db, "sql", theory="expert", confirm=True)
        assert a.ratings(db)["sql"].practical == "unknown"
    original = storage.DATABASE.read_bytes()
    args = ["accessibility", "analyze", "--job-id", "1"]
    assert main(args) == 0
    assert "Accessible on assessed requirements" in capsys.readouterr().out
    outputs = []
    for _ in range(2):
        assert main(args + ["--json"]) == 0
        outputs.append(capsys.readouterr().out)
    assert outputs[0] == outputs[1]
    data = json.loads(outputs[0])
    assert data["total"] == data["assessed"] == 1
    assert data["requirements"][1]["status"] == "gap"
    assert main(args[:-1] + ["99"]) == 1
    assert results() == before and storage.DATABASE.read_bytes() == original


@pytest.mark.parametrize(
    "body,expected",
    [
        ("Required: basic practical Python.", ["Insufficient information"]),
        ("", ["Insufficient information"]),
        (
            INTRO + "Required: basic practical Python. Expert practical SQL.",
            [
                "Skill gaps identified",
                "Non-skill barriers identified",
                "Insufficient information",
            ],
        ),
    ],
)
def test_sparse_and_combined(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: str, expected: list[str]
) -> None:
    from dataclasses import asdict

    monkeypatch.chdir(tmp_path)
    with storage.database(create=True):
        pass
    with inv.connection(write=True, init=True, granular=True) as db:
        for skill in ("Python", "SQL"):
            db.execute(
                "INSERT INTO skill_inventory(id,name,family,custom,current_level,confirmed) VALUES(?,?,?,0,'basic',1)",
                (skill.lower(), skill, "Tools"),
            )
        job = JobPosting(
            "lever",
            "board",
            "1",
            "Example",
            "Data Scientist",
            "https://example.org",
            description=body,
        )
        checks = [
            {
                "rule": "sponsorship",
                "status": "UNKNOWN",
                "reason": "no explicit policy identified",
            }
        ]
        if body.startswith(INTRO):
            checks.append(
                {
                    "rule": "experience",
                    "status": "INELIGIBLE",
                    "reason": "posting minimum: 8 years",
                }
            )
            job = JobPosting(
                "lever",
                "board",
                "1",
                "Example",
                "Data Scientist",
                "https://example.org",
                description=body + " Required: 8 years of professional experience.",
            )
        db.execute(
            """INSERT INTO jobs(source,board,external_id,first_seen,last_seen,canonical,content_hash,posting,settings,assessment,queue)
        VALUES('lever','board','1','','','','',?,'',?,'review')""",
            (
                json.dumps(asdict(job)),
                json.dumps({"decision": {"eligibility": {"checks": checks}}}),
            ),
        )
        assert a.analyze(db, 1).findings == expected


def test_company_and_equal_opportunity_language() -> None:
    assert not a.constraints(
        "We have a 25+ year track record of innovation. We hire without regard to veteran status, citizenship, or religion.",
        {},
    )


def test_stored_policy_and_experience_are_independent() -> None:
    checks = a.constraints(
        "Required: 8 years of industry experience.",
        {
            "priority": {"authorization": {"checks": []}},
            "decision": {
                "eligibility": {
                    "checks": [
                        {
                            "rule": "experience",
                            "status": "INELIGIBLE",
                            "reason": "posting minimum: 8 years",
                        }
                    ]
                }
            },
        },
    )
    assert checks[0].status == "barrier"
