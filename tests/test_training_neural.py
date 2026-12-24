import json
import sqlite3

import pytest

pytest.importorskip("sklearn")
import numpy as np

import training_neural as nn


def sample():
    return (
        np.random.default_rng(42).normal(size=(60, 12)),
        np.arange(60) % 4,
        np.arange(60) % 5,
    )


@pytest.mark.parametrize("binary", [False, True])
def test_replay(binary, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("Unexpected database access")

    monkeypatch.setattr(sqlite3, "connect", forbidden)
    x, y, f = sample()
    y = nn.base.targets([{"rating": int(i)} for i in y], binary)
    assert y[:4].tolist() == ([0, 0, 1, 1] if binary else [0, 1, 2, 3])
    matched = np.ones(len(x), bool)
    result = nn.experiment(x, y, f, 4, matched)
    assert result == nn.experiment(x, y, f, 4, matched)
    restored = json.loads(json.dumps(result["models"]))
    for i, model in enumerate(restored):
        p = nn.predict(model, x[f == i])
        np.testing.assert_allclose(p, np.array(result["probabilities"])[f == i])
        np.testing.assert_allclose(p.sum(axis=1), 1)
        assert model["classes"] == list(range(2 if binary else 4))


def test_held_out_labels_and_scaling():
    x, y, f = sample()
    test = f == 0
    x[test, 0] = 1e6
    x[1, 0] = np.nan
    matched = np.ones(len(x), bool)
    a = nn.experiment(x, y, f, 3, matched)
    y[test] = (y[test] + 1) % 4
    b = nn.experiment(x, y, f, 3, matched)
    model = a["models"][0]
    assert model == b["models"][0]
    assert model["median"][0] == np.nanmedian(x[~test, 0])
    assert model["mean"][0] == pytest.approx(
        np.nan_to_num(x[~test, 0], nan=model["median"][0]).mean()
    )


def test_order_and_score():
    cols = list("abcdefghijkl")
    row = dict(zip(cols, range(12), strict=True))
    assert nn.matrix([dict(reversed(list(row.items())))], cols).tolist() == [
        list(range(12))
    ]
    with pytest.raises(ValueError):
        nn.matrix([{**row, "rating": 3}], cols)
    assert nn.ranking(np.arange(4), np.eye(4))["score"] == [0, 0, 0.5, 1]


@pytest.mark.parametrize("key", ["description_group", "employer_group", "group"])
def test_leakage(key):
    rows = [
        dict.fromkeys(("description_group", "employer_group", "group"), i)
        for i in range(5)
    ]
    saved = {"employer": {"fold": list(range(5))}}
    nn.checked_folds(rows, "employer", saved, saved)
    rows[1][key] = 0
    with pytest.raises(ValueError, match="leakage"):
        nn.checked_folds(rows, "employer", saved, saved)
