import json
import sqlite3
from pathlib import Path

import pytest

import training_features as f


def skill(p: str, t: str) -> f.Row:
    return {
        "practical": p,
        "theoretical": t,
        "practical_confirmed": True,
        "theoretical_confirmed": True,
    }


def test_dimensions_and_unknown() -> None:
    req = {
        k: {"kind": "required", "confidence": "high"} for k in ("python", "cuda", "c++")
    }
    v = f.compute(
        "Required: Python and CUDA and C++.",
        req,
        {"python": skill("none", "advanced"), "cuda": skill("basic", "unknown")},
    )
    assert v["required_practical"] == 0.5
    assert v["required_theoretical"] == 1
    assert v["known_share"] == 0.5
    assert list(v) == list(f.DEFINITIONS)


def test_absence_is_not_unknown() -> None:
    req = {"molecular dynamics": {"kind": "required", "confidence": "high"}}
    skills = {"simulation": skill("advanced", "advanced")}
    body = "Required: molecular dynamics."
    assert f.compute(body, req, skills)["specialist_absences"] is None
    skills["molecular dynamics"] = skill("none", "none")
    v = f.compute(body, req, skills)
    assert v["specialist_absences"] == v["mandatory_absences"] == 1
    assert v["required_practical"] == 0
    assert (
        f.compute(
            "Must have experience with molecular dynamics or Python.", req, skills
        )["mandatory_absences"]
        is None
    )


def test_empty_and_unresolved() -> None:
    v = f.compute("Python", {}, {})
    assert v["terms"] == 0 and all(x is None for x in list(v.values())[1:])
    r = f.compute(
        "Python",
        {"python": {"kind": "requested", "confidence": "medium"}},
        {"python": skill("working", "none")},
    )
    assert r["uncertain_share"] == 1
    assert r["requested_practical"] == 1 and r["requested_theoretical"] == 0
    assert r["required_practical"] is None


def test_build_alignment_and_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("Unexpected database access")

    monkeypatch.setattr(sqlite3, "connect", forbidden)
    jobs = [
        {
            "job": 1000 - i,
            "group": i,
            "description_group": "text",
            "employer_group": "employer",
            "review_date": None,
            "source": "fixture",
            "key": i,
            "text_source": "snapshot",
            "rubric": "test",
            "rating": i % 4,
            "description": "Preferred: Python.",
            "requirements": {"python": {"kind": "preferred", "confidence": "high"}}
            if i % 2
            else {},
        }
        for i in range(97)
    ]

    def run() -> Path:
        files = {
            "examples.jsonl": b"\n".join(json.dumps(j).encode() for j in jobs),
            "skills.jsonl": json.dumps(
                {"id": "python", **skill("working", "none")}
            ).encode(),
        }
        manifest = json.dumps(
            {
                "sha256": {k: f.sha(v) for k, v in files.items()},
                "skills": 1,
                "counts": {"examples": 97},
            }
        ).encode()
        ref = f.sha(manifest)
        folder = tmp_path / "technical-1" / ref[:16]
        folder.mkdir(parents=True)
        (folder / "manifest.json").write_bytes(manifest)
        for k, v in files.items():
            (folder / k).write_bytes(v)
        out = f.generate(tmp_path, ref)
        assert f.generate(tmp_path, ref) == out
        assert all((folder / k).read_bytes() == v for k, v in files.items())
        return out

    out = run()
    matrix = json.loads((out / "matrix.json").read_bytes())
    index = json.loads((out / "index.json").read_bytes())
    labels = json.loads((out / "labels.json").read_bytes())
    assert len(matrix) == len(index) == len(labels) == 97
    for i, row in enumerate(matrix):
        assert index[i]["job"] == labels[i]["job"] == 1000 - i
        assert labels[i]["rating"] == i % 4 and row[0] == i % 2
    jobs[0].update(rating=3, feedback="new", fit=99)
    other = run()
    assert (out / "matrix.json").read_bytes() == (other / "matrix.json").read_bytes()
    assert (out / "labels.json").read_bytes() != (other / "labels.json").read_bytes()
