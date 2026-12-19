"""Fictional CVs and private files in temporary directories only."""

import hashlib
import json
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import pytest

from job_scout.calibration import experience_cli as cli
from job_scout.calibration.evidence import Competency, Dimension, ExperimentalEvidence
from job_scout.calibration.experience import CVS, Review, extract_cv

BODY = (
    "SKILLS\r\n● CUDA\r\nWORK EXPERIENCE\r\nExample University 2020 - 2022\r\n"
    "● Built Python data pipelines and\r\nreduced runtime by 20%.\r\n"
    "● Collaborated on Python simulations.\r\n"
    "SELECTED PROJECTS\r\nLab prototype 2023\r\n"
    "● The team tested C++ and GPU computing.\r\n"
    "PUBLICATIONS\r\n● Unrelated item.\r\n"
)


@pytest.fixture
def inv(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ExperimentalEvidence:
    monkeypatch.chdir(tmp_path)
    CVS.mkdir(parents=True)
    (CVS / "one.txt").write_bytes(BODY.encode())
    d = Dimension("none", True, None)
    return ExperimentalEvidence(
        {
            s: Competency(s, d, d)
            for s in (
                "python",
                "simulation",
                "molecular dynamics",
                "c",
                "c++",
                "data pipelines",
                "cuda",
                "gpu computing",
            )
        },
        "test",
        {},
        frozenset(),
        frozenset(),
    )


def test_provenance(inv: ExperimentalEvidence) -> None:
    first, second, third = extract_cv(CVS / "one.txt", inv)
    assert first.context == "academic" and first.contribution == "individual wording"
    assert first.documented_outcomes == (first.responsibility,)
    assert first.competencies == ("data pipelines", "python")
    assert second.contribution == "collaborative wording" and second.competencies == (
        "python",
        "simulation",
    )
    assert third.competencies == ("c++", "gpu computing") and third.context == "unknown"
    for x in (first, second, third):
        for span in (x.heading, x.evidence):
            assert span.sha256 == hashlib.sha256(BODY.encode()).hexdigest()
            assert span.excerpt == BODY[span.start : span.end]
    assert "\r\n" in first.evidence.excerpt and third.uncertainty
    assert all(x.practical.level == "none" for x in inv.competencies.values())


def test_reseed_and_history(inv: ExperimentalEvidence) -> None:
    records, n = cli.load(inv, seed=True)
    assert n == 0 and len(records) == 3
    k = next(iter(records))
    assert records[k].review == Review(k)
    assert records[k].review.duration_months is None
    assert records[k].review.production_deployment == "unknown"
    cli.save(
        inv,
        Review(
            k,
            "user-confirmed",
            "academic",
            "no",
            "unknown",
            6,
            "Implemented validation.",
        ),
        0,
    )
    current, n = cli.load(inv, seed=True)
    assert current[k].review.production_deployment == "no"
    assert (
        current[k].review.reviewed_at and current[k].experience == records[k].experience
    )
    assert current[k].review.duration_months == 6 and n == 1
    with pytest.raises(ValueError):
        cli.save(inv, Review(k, "rejected"), 0)
    cli.save(inv, Review(k, "rejected"), 1)
    assert cli.load(inv)[0][k].review.status == "rejected"
    assert len(list(cli.ROOT.glob("review-*.json"))) == 2
    assert all(p.stat().st_mode & 0o077 == 0 for p in cli.ROOT.iterdir())


@pytest.mark.parametrize(
    "change",
    [
        "hash",
        "missing",
        "link",
        "version",
        "excerpt",
        "heading",
        "offset",
        "claim",
        "competency",
        "status",
        "duplicate",
    ],
)
def test_fail_closed(inv: ExperimentalEvidence, change: str) -> None:
    cli.load(inv, seed=True)
    path = cli.ROOT / "drafts.json"
    data = json.loads(path.read_bytes())
    first = data["drafts"][0]
    x = first["experience"]
    source = CVS / "one.txt"
    if change == "hash":
        source.write_bytes(b"\r\n" + BODY.encode())
    elif change == "missing":
        source.unlink()
    elif change == "link":
        source.rename(CVS / "copy")
        source.symlink_to("copy")
    elif change == "version":
        data["version"] = "future"
    elif change == "excerpt":
        x["evidence"]["excerpt"] = "invented"
    elif change == "heading":
        x["heading"]["excerpt"] = "different"
    elif change == "offset":
        x["evidence"]["start"] += 1
    elif change == "claim":
        x["documented_outcomes"].append("invented")
    elif change == "competency":
        x["competencies"].append("cuda")
    elif change == "status":
        first["review"]["status"] = "user-confirmed"
    else:
        data["drafts"].append(first)
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        cli.load(inv, seed=True)


def test_source_ambiguity(inv: ExperimentalEvidence) -> None:
    (CVS / "two.txt").write_bytes(BODY.encode())
    with pytest.raises(ValueError, match="Duplicate"):
        cli.load(inv, seed=True)
    (CVS / "two.txt").write_text("PROJECTS\nDemo 2021\n● Did not use Python.")
    records, _ = cli.load(inv, seed=True)
    assert len(records) == 4
    project = list(records.values())[-1].experience
    assert project.contribution == "project only" and not project.competencies
    with pytest.raises(ValueError):
        cli.load(replace(inv, _ambiguous=frozenset({"python"})))


def test_explicit_review(
    inv: ExperimentalEvidence, capsys: pytest.CaptureFixture[str]
) -> None:
    with patch.object(cli, "load_evidence", return_value=inv):
        assert cli.main(["seed"]) == 0
        assert cli.main(["list", "--status", "draft"]) == 0
        assert "runtime" not in capsys.readouterr().out
        k = next(iter(cli.load(inv)[0]))
        assert cli.main(["show", "missing"]) == 1
        with patch("builtins.input", return_value="no"):
            assert cli.main(["review", k, "user-confirmed"]) == 1
        assert cli.load(inv)[1] == 0
        with patch("builtins.input", return_value="yes"):
            assert cli.main(["review", k, "user-confirmed", "--deployment", "no"]) == 0
        assert cli.main(["verify"]) == 0
        assert cli.load(inv)[0][k].review.production_deployment == "no"


def test_invalid_claims(inv: ExperimentalEvidence) -> None:
    records, n = cli.load(inv, seed=True)
    k = next(iter(records))
    for review in (
        Review("missing"),
        Review(k, "rejected", leadership="yes"),
        Review(k, "user-confirmed", duration_months=-1),
    ):
        with pytest.raises(ValueError):
            cli.save(inv, review, n)
    cli.save(inv, Review(k, "user-confirmed"), 0)
    path = cli.ROOT / "review-000001.json"
    data = json.loads(path.read_bytes())
    data["review"]["experience_id"] = "unknown"
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        cli.load(inv)
