import sqlite3
from pathlib import Path

import pytest

pytest.importorskip("sklearn")
import numpy as np

from training_baseline import compare, evaluate, folds, metrics, pipeline, targets


def fixtures() -> list[dict[str, int]]:
    return [
        {"rating": i % 4, "group": i, "description_group": i, "employer_group": i // 4}
        for i in range(60)
    ]


def test_labels() -> None:
    jobs = fixtures()[:4]
    assert targets(jobs, True).tolist() == [0, 0, 1, 1]
    assert targets(jobs, False).tolist() == [0, 1, 2, 3]


@pytest.mark.parametrize("employer", [False, True])
def test_groups(employer: bool) -> None:
    jobs = fixtures()
    jobs[0]["description_group"] = 4
    jobs[4]["group"] = 8
    f = folds(jobs, employer)
    assert f[0] == f[4] == f[8]
    for key in ["group", "description_group"] + (
        ["employer_group"] if employer else []
    ):
        for value in {j[key] for j in jobs}:
            assert (
                len({a for a, j in zip(f, jobs, strict=True) if j[key] == value}) == 1
            )
    for j in jobs:
        j["rating"] = 0
    assert np.array_equal(f, folds(jobs, employer))


def test_train_only() -> None:
    model = pipeline().fit([[1, 1], [np.nan, 2], [3, 3], [9, 4]], [0, 1, 0, 1])
    model.predict([[90000, np.nan]])
    assert model[0].statistics_.tolist() == [3, 2.5]
    assert model[0].indicator_.features_.tolist() == [0]
    assert model[1].mean_.tolist() == [4, 2.5, 0.25]


def test_scores() -> None:
    r = metrics(np.array([0, 0, 0, 1]), np.array([0, 0, 1, 1]), 2)
    assert r["matrix"] == [[2, 1], [0, 1]]
    assert r["balanced_accuracy"] == pytest.approx(5 / 6)
    assert r["macro_f1"] == pytest.approx((0.8 + 2 / 3) / 2)
    assert r["precision"] == [1, 0.5]


def test_readonly(tmp_path: Path) -> None:
    db = tmp_path / "demo.sqlite3"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE jobs(id,posting,assessment)")
        conn.execute(
            """INSERT INTO jobs VALUES(1,'{"company":"demo","title":"job","description":"text"}','{"fit":{"version":"fit-v3","score":70}}')"""
        )
    conn.close()
    before = db.read_bytes()
    j = {"job": 1, "employer": "demo", "title": "job", "description": "text"}
    assert compare([j, {**j, "description": "changed"}], db)[0] == [70, None]
    assert before == db.read_bytes()


def test_repeat_and_score_isolation() -> None:
    rows = fixtures()
    x = np.array([[i % 7, np.nan if i % 5 == 0 else i % 9] for i in range(60)])
    a = evaluate(rows, x, ["a", "b"], [70.0] * 60, 45)
    assert a == evaluate(rows, x, ["a", "b"], [70.0] * 60, 45)
    b = evaluate(rows, x, ["a", "b"], [0.0] * 60, 45)
    for task in ["binary", "four"]:
        assert a["grouped"][task]["predictions"] == b["grouped"][task]["predictions"]
