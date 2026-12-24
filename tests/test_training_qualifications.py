import pytest

pytest.importorskip("sklearn")
import training_qualifications as q


def skill(p: str, t: str) -> q.Row:
    return {
        "practical": p,
        "theoretical": t,
        "practical_confirmed": True,
        "theoretical_confirmed": True,
    }


def features(text: str, **extra: q.Row) -> q.Row:
    skills = {
        "python": skill("working", "advanced"),
        "cuda": skill("none", "none"),
        "machine learning": skill("advanced", "advanced"),
        **extra,
    }
    return q.extract(text, {}, skills, q.links({"reviews": [], "results": []}))[0]


def test_alternatives() -> None:
    x = features("Required: Python or CUDA. Preferred: CUDA.")
    assert x["mandatory"] == 1 and x["preferred"] == 0 and x["absences"] == 0
    assert features("Required: CUDA or PyTorch.")["mandatory"] is None
    assert features("Required: CUDA and Python.")["absences"] == 1


def test_local_cues() -> None:
    x = features(
        "You have programming skills in Python (required) and CUDA (beneficial)."
    )
    assert x["mandatory"] == 1 and x["preferred"] == 0
    assert features("CUDA is not required.")["groups"] == 0
    assert features("Required: PhD in physics.")["groups"] == 0
    assert features("Building this plant requires physics.")["mandatory"] is None


def test_depth() -> None:
    x = features("Must have advanced proficiency in Python.")
    assert x["practical"] == 0 and x["theoretical"] == 1 and x["mandatory"] is None
    assert features("Required: Python.")["mandatory"] == 1
    assert features("Research experience in Python is required.")["mandatory"] is None


def test_specialist() -> None:
    s = "Required: reinforcement learning."
    assert features(s)["specialist_gaps"] is None
    assert (
        features(s, **{"reinforcement learning": skill("none", "none")})[
            "specialist_gaps"
        ]
        == 1
    )
    assert (
        features(
            "Required: LLM fine-tuning.",
            **{"large language models": skill("advanced", "advanced")},
        )["mandatory"]
        is None
    )


def test_project_scope_and_leakage() -> None:
    ref = {"record_id": "fixture", "skill": "data engineering"}
    evidence = q.links(
        {
            "reviews": [[{**ref, "outcome": "transferable"}]],
            "results": [
                {"reference": {"link": ref}, "status": "supported", "kind": "practical"}
            ],
        }
    )
    body = "Required: data engineering."
    skills = {"data engineering": skill("none", "none")}
    a = q.extract(body, {"data engineering": {"label": 3}}, skills, evidence)
    assert a == q.extract(body, {"data engineering": {"label": 0}}, skills, evidence)
    assert a[0]["transferable"] == 1 and a[0]["direct"] == 0 and a[0]["mandatory"] == 0


def test_empty() -> None:
    assert features("")["mandatory"] is None
    assert features("")["groups"] == 0
