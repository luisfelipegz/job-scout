import json
import sqlite3

import numpy as np
import pytest

pytest.importorskip("sklearn")
import training_final as f


def fixture():
    x = np.random.default_rng(12).normal(size=(40, 12))
    x[::2, 0] = np.nan
    y = np.arange(40) % 4
    return x, y


def test_full_fit_replay(tmp_path, monkeypatch):
    monkeypatch.setattr(f.base, "ROOT", tmp_path)
    x, y = fixture()
    net = f.nn.fit(x, y, 20261224)
    assert net == f.nn.fit(x, y, 20261224)
    model = {"columns": list(f.qa.DEFS), "features": f.nn.FEATURE, "network": net}
    path = f.save("test", model)
    reloaded = f.load_model(path)
    np.testing.assert_array_equal(
        f.nn.predict(net, x), f.nn.predict(reloaded["network"], x)
    )
    assert np.isfinite(f.nn.predict(net, x)).all()
    model["columns"].reverse()
    with pytest.raises(ValueError):
        f.load_model(f.save("test", model))


def test_inference_and_skills(monkeypatch):
    def forbid(*args, **kwargs):
        raise AssertionError("Unexpected database connection")

    monkeypatch.setattr(sqlite3, "connect", forbid)
    x, y = fixture()
    model = {"network": f.nn.fit(x, y, 20261224), "columns": list(f.qa.DEFS)}
    evidence = f.qa.links({"reviews": [], "results": []})
    skills = {
        "python": {
            "practical": "working",
            "theoretical": "working",
            "practical_confirmed": True,
            "theoretical_confirmed": True,
        }
    }
    body = (
        "Required: Python. "
        + "The successful applicant will collaborate with researchers on a variety of original experiments and publish their results as part of the laboratory team. "
        * 2
    )
    post = {
        "job": 123,
        "description": body,
        "fit": 80,
        "version": "fit-v3",
        "queue": "Review",
    }
    copy = json.dumps(post)
    a = f.infer(post, model, skills, evidence)
    assert list(a["features"]) == model["columns"]
    assert a["features"]["practical"] == 1
    assert a["S"] == a["classes"][3] + 0.5 * a["classes"][2]
    assert a["hybrid"] == (0.8 + a["S"]) / 2
    edited = {"python": {**skills["python"], "practical": "none"}}
    assert f.changes(skills, edited)["changed"] == ["python"]
    assert f.infer(post, model, edited, evidence)["features"]["practical"] == 0
    assert f.infer(post, model, {}, evidence)["features"]["practical"] is None
    assert json.dumps(post) == copy
    assert (
        f.infer({**post, "version": "other"}, model, skills, evidence)["hybrid"] is None
    )


def test_order_and_fallback(monkeypatch):
    posts = [{"job": i, "queue": "Priority"} for i in (1, 3, 2)]

    def score(post, *args):
        return {"features": {"groups": 1}, "hybrid": post["job"] / 4}

    monkeypatch.setattr(f, "infer", score)
    a = f.shadow(posts, {}, {}, {})
    assert a == f.shadow(posts, {}, {}, {})
    assert [r["job"] for r in a["proposed"]] == [3, 2, 1]

    def broken(post, *args):
        if post["job"] == 2:
            raise ValueError("missing")
        return score(post)

    monkeypatch.setattr(f, "infer", broken)
    b = f.shadow(posts, {}, {}, {})
    assert b["fallback"] and [r["job"] for r in b["proposed"]] == [1, 3, 2]
    monkeypatch.setattr(
        f, "infer", lambda *args: {"hybrid": 0.5, "features": {"groups": 0}}
    )
    assert f.shadow(posts, {}, {}, {})["fallback"]
