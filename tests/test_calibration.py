"""Fictional calibration fixtures. Never depend on the operator's private data."""

import csv
import hashlib
import json
import math
import sqlite3
from dataclasses import asdict, replace
from pathlib import Path

import pytest

from job_scout.__main__ import main
from job_scout.calibration import dataset as d
from job_scout.calibration.experiments import discount, transfer
from job_scout.calibration.metrics import Point, measure, ndcg, ranks
from job_scout.models import JobPosting
from job_scout.profile import load_profile

EXAMPLE = Path(__file__).resolve().parents[1] / "examples/profile.example.toml"
BODY = "Python, scientific computing, machine learning research. Hands-on expertise in molecular simulation. Enhanced sampling."


@pytest.fixture
def sample(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(tmp_path)
    Path("private").mkdir()
    Path("private/profile.toml").write_bytes(EXAMPLE.read_bytes())
    Path("private/search.toml").write_text("[search]")
    db = sqlite3.connect("private/job-scout.sqlite3")
    db.executescript("""
    CREATE TABLE jobs(id INTEGER PRIMARY KEY,posting,queue,application);
    CREATE TABLE publication(job,original,last_published,modified,confidence,provenance);
    CREATE TABLE job_links(first_id,second_id);
    CREATE TABLE sheet_sync(state);
    """)
    source = Path("source.md")
    pairs = []
    with source.open("w") as md, Path("fixture.csv").open("w", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(list(d.Label.__annotations__))
        for i, grade in enumerate([1] * 4 + [2] * 14 + [3] * 12, 1):
            key = 70000 + i
            pairs.append((key, grade))
            job = JobPosting(
                "lever",
                "sample",
                str(i),
                "A-B",
                "Research Scientist",
                "https://example.org",
                "London, UK" if i == 1 else "Chicago, IL",
                None
                if i == 3
                else BODY
                if i == 1
                else BODY.split(".")[0] + f" project {i}",
            )
            db.execute(
                "INSERT INTO jobs VALUES (?,?,'review','none')",
                (key, json.dumps(asdict(job))),
            )
            line = [i, key, "A B", "Research Scientist", 92, 35, grade]
            print("| " + " | ".join(map(str, line)) + " |", file=md)
            writer.writerow([*line, "2026-12-14", "human", ""])
    db.commit()
    db.close()
    monkeypatch.setattr(
        d, "MAPPING", hashlib.sha256(json.dumps(pairs).encode()).hexdigest()
    )
    monkeypatch.setattr(
        d, "SNAPSHOT", hashlib.sha256(Path("fixture.csv").read_bytes()).hexdigest()
    )
    return source


def test_offline(sample: Path, capsys: pytest.CaptureFixture[str]) -> None:
    database = Path("private/job-scout.sqlite3")
    before = database.read_bytes()
    path = d.ROOT / "labels.csv"
    args = ["eval", "validate", "--import-markdown", str(sample)]
    assert main(args) == 0
    stamp = path.stat().st_mtime_ns
    assert main(args) == 0 and path.stat().st_mtime_ns == stamp
    assert path.read_bytes() == Path("fixture.csv").read_bytes()
    assert main(["eval", "baseline"]) == 0
    assert main(["eval", "compare"]) == 0
    report = d.ROOT / "compare.json"
    first = report.read_bytes()
    assert main(["eval", "compare"]) == 0 and report.read_bytes() == first
    data = json.loads(first)
    assert len(data["rows"]) == 30
    base = json.loads((d.ROOT / "baseline.json").read_text())
    for r, a in zip(data["rows"], base["rows"], strict=True):
        assert r["fit"] == a["fit"]
        assert r["scores"]["A"] == a["scores"]["A"]
        if r["fit"]["score"] is not None:
            assert sum(r["fit"]["contributions"].values()) == pytest.approx(
                r["fit"]["score"], abs=0.01
            )
    first_row = data["rows"][0]
    assert first_row["scores"]["B"]["technical"] < first_row["scores"]["A"]["technical"]
    assert first_row["scores"]["B"]["priority"] < first_row["scores"]["A"]["priority"]
    assert (
        data["metrics"]["A technical"]["order"]
        != data["metrics"]["A priority"]["order"]
    )
    missing = data["rows"][2]
    assert "unknown" in missing["description"]
    assert not any(missing["posting_excerpts"].values())
    capsys.readouterr()
    assert main(["eval", "explain", "--job-id", "70001"]) == 0
    assert json.loads(capsys.readouterr().out)["fit"] == first_row["fit"]
    assert database.read_bytes() == before


@pytest.mark.parametrize(
    ("old", "new", "error"),
    [
        ("70001", "70002", "distinct"),
        ("70001", "99999", "missing"),
        ("A B", "Wrong", "employer mismatch"),
        ("Research Scientist", "Other", "title mismatch"),
        ("35 | 1", "35 | 4", "rating"),
        ("35 | 1", "35 | 3", "distribution"),
        ("92 |", "90 |", "snapshot"),
    ],
)
def test_reject(
    sample: Path, old: str, new: str, error: str, capsys: pytest.CaptureFixture[str]
) -> None:
    sample.write_text(sample.read_text().replace(old, new, 1))
    with pytest.raises(SystemExit):
        main(["eval", "validate", "--import-markdown", str(sample)])
    assert error in capsys.readouterr().err
    assert not (d.ROOT / "labels.csv").exists()


def test_swapped(sample: Path) -> None:
    path = Path("fixture.csv")
    labels = d.read(path)
    with pytest.raises(ValueError, match="30"):
        d.validate(labels[:-1])
    labels[0] = replace(labels[0], user_rating=3)
    labels[-1] = replace(labels[-1], user_rating=1)
    d.validate(labels)
    with pytest.raises(ValueError, match="assignments"):
        d.validate_version(labels, path)


def test_metrics() -> None:
    assert measure([])["p5"] is None
    assert ndcg([0], 10) is None
    assert ndcg([1, 3], 2) == pytest.approx(
        (1 + 7 / math.log2(3)) / (7 + 1 / math.log2(3))
    )
    assert ranks([8, 4, 8]) == [2.5, 1, 2.5]
    assert measure([Point(1, 1, 9), Point(2, 2, 5), Point(3, 3, 1)])[
        "rho"
    ] == pytest.approx(-1)
    rows = [
        Point(i, 3 if i <= 4 else 1, 9, ("ml", "research")) for i in range(10, 0, -1)
    ]
    m = measure(rows)
    assert m["order"] == list(range(1, 11))
    assert m["p5"] == 0.8 and m["p10"] == 0.4 and m["weak20"] == 6
    assert m["coverage"]["ml"]["strong"] == m["coverage"]["research"]["strong"] == 4
    assert m["rho"] is None and measure(rows[:1])["p5"] == 0


@pytest.mark.parametrize(
    "body",
    [
        "",
        "Python and C++ for molecular simulation. Enhanced sampling.",
        "Preferred hands-on expertise in molecular simulation. Enhanced sampling.",
        "Hands-on expertise in molecular simulation or ML. Enhanced sampling.",
        "Quantum algorithms or numerical simulation. Quantum circuits.",
        "Research software in C++ on-call.",
        "Have built Python interop layers in production.",
    ],
)
def test_no_discount(body: str) -> None:
    assert discount(body, load_profile(EXAMPLE))[0] == 1


def test_specialization() -> None:
    profile = load_profile(EXAMPLE)
    assert discount(BODY, profile)[0] == 0.75
    assert (
        discount(BODY, replace(profile, experience=("molecular simulation",)))[0] == 1
    )
    assert (
        discount("Experience developing production software. On-call.", profile)[0]
        == 0.9
    )


def test_transfer() -> None:
    profile = replace(
        load_profile(EXAMPLE),
        qualifications=("phd",),
        skills={"python": "advanced"},
        experience=(
            "physics",
            "hypothesis testing",
            "data analysis",
            "semiconductor characterization",
            "scientific instrumentation",
        ),
    )
    for body in (
        "Perform electrical characterization on probe stations.",
        "PhD in physics. Statistical methods to build predictive models in Python.",
    ):
        assert transfer(body, profile)
        assert not transfer(body, replace(profile, experience=()))
    assert not transfer(
        "Semiconductor device design. Physics PhD. Trading in Python.", profile
    )
