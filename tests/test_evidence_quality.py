"""Scoped accessibility rules and read-only calibration ordering."""

import pytest

from job_scout import accessibility as a
from job_scout.portfolio import Context
from job_scout.skills.calibration_queue import collect
from job_scout.skills.extract import extract


@pytest.mark.parametrize(
    "phrase,dimension,level",
    [
        ("expert in Python", None, "expert"),
        ("expert with Python", None, "expert"),
        ("ability to use Python", "practical", None),
        ("hands-on expertise with Python", "practical", None),
        ("hands-on work with Python", "practical", None),
        ("theoretical knowledge of Python", "theoretical", None),
        ("knowledge of Python", None, None),
        ("theoretical Python", None, None),
        ("five years of experience with Python", "practical", None),
        ("ability to program in Python", "practical", None),
        ("advanced theoretical knowledge of Python", "theoretical", "advanced"),
    ],
)
def test_evidence(phrase: str, dimension: str | None, level: str | None) -> None:
    (r,) = a.requirements(1, "Required: " + phrase + ".", {})
    assert (r.dimension, r.threshold) == (dimension, level)
    assert r.evidence.term == "Python"


def test_lists_and_context() -> None:
    body = "Required: experience in a programming language (Python, C++) is highly desired Must work weekends."
    assert {r.importance for r in a.requirements(1, body, {})} == {"preferred"}
    text = "Required: engineering tools (e.g. ANSYS, Matlab)."
    assert {r.importance for r in a.requirements(1, text, {})} == {"unspecified"}
    assert extract(text)["ansys"].kind == "required"
    assert not a.requirements(1, "Required: rotating AWS schedules.", {})
    assert not a.requirements(
        1, "For simulation results to count, we must check reliability.", {}
    )
    assert a.requirements(1, "Required: experience with AWS.", {})[0].skill == "aws"
    assert all(
        r.importance == "unspecified"
        for r in a.requirements(1, "Required: experience with Python or SQL.", {})
    )


def test_contextual_transformers() -> None:
    text = "Required: familiarity with autoregressive sequence models, such as Transformers."
    assert any(r.skill == "transformer models" for r in a.requirements(1, text, {}))
    assert a.requirements(1, "Required: electrical transformers.", {})[0].skill is None


def test_order_and_overlap() -> None:
    known = {
        "machine learning": a.Rating(),
        "deep learning": a.Rating("advanced", "expert"),
        "sql": a.Rating("unknown", "none"),
        "transformers": a.Rating(),
    }
    jobs = []
    contexts = {}
    for k, text in enumerate(
        [
            "Required: machine learning and deep learning. Experience with transformers.",
            "Required: practical SQL. Preferred: theoretical knowledge of SQL.",
        ]
    ):
        contexts[k] = Context(
            "Example", ["ml"], 90, "strong", "UNKNOWN", "review", "hash"
        )
        jobs.append(
            a.summarize(
                k, "Example", "Research", "usable", a.requirements(k, text, known), []
            )
        )
    rows = collect(contexts, jobs, known)
    assert [r.skill for r in rows] == ["sql", "machine learning"]
    assert rows[1].narrower == {0} and rows[1].broad and rows[1].rating == a.Rating()
    assert not rows[0].preferred
    assert rows == collect(contexts, jobs[::-1], known)


def test_example_favors_experience_wording() -> None:
    contexts = {
        k: Context("Demo", ["modeling"], 90, "strong", "UNKNOWN", "review", "hash")
        for k in [1, 2]
    }
    known = {"simulation": a.Rating()}
    jobs = [
        a.summarize(k, "Demo", "Research", "usable", a.requirements(k, body, known), [])
        for k, body in enumerate(
            ["Required: simulation.", "Required: experience with simulation."], 1
        )
    ]
    (item,) = collect(contexts, jobs, known)
    assert item.example and item.example[0] == 2
