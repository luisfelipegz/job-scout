import sqlite3
from pathlib import Path

import pytest

pytest.importorskip("sklearn")
import training_hybrid as h


def sample():
    return [
        {
            "job": i,
            "group": i,
            "queue": "priority" if i < 12 else "review",
            "fit": 1,
            "priority": 1,
            "logistic": i,
            "neural": i,
            "hybrid": i,
            "rating": i % 4,
            "gap": i == 16,
        }
        for i in range(24)
    ]


def test_identity_and_ties():
    rows = sample()
    result = h.compare(rows, True)
    assert result == h.compare(rows[::-1], True)
    assert result["fit"]["order"] == list(range(24))
    for r in result.values():
        assert sorted(r["order"]) == list(range(24))
        assert set(r["order"][:12]) == set(range(12))
        assert r["10"]["relevant_retained"] == 12
    with pytest.raises(ValueError):
        h.compare(rows + [rows[0]], False)


def test_gain_and_promotions():
    rows = sample()
    best = sorted(rows, key=lambda r: -r["rating"])
    m = h.metrics(best, rows, 10)
    assert m["precision"] == m["ndcg"] == 1
    m = h.metrics(rows[::-1], rows, 10)
    assert m["promoted_zero"] == [20, 16] and m["specialist_fp"] == [16]
    assert m["demoted"] == [2, 3, 6, 7]
    with pytest.raises(ValueError):
        h.metrics(rows[1:], rows, 10)


def test_readonly(tmp_path: Path):
    path = tmp_path / "jobs.db"
    db = sqlite3.connect(path)
    with db:
        db.execute("CREATE TABLE jobs(id,queue,assessment)")
        db.executemany(
            "INSERT INTO jobs VALUES(?,?,?)",
            [
                (
                    i,
                    q,
                    '{"fit":{"version":"fit-v3","score":75},"priority":{"value":30}}',
                )
                for i, q in enumerate(["priority", "review", "audit"])
            ],
        )
    db.close()
    before = path.read_bytes()
    rows = [{"job": i, "comparison": "matched", "score": 75} for i in range(3)]
    h.selection(path, rows, h.base.digest(before))
    assert [r["selected"] for r in rows] == [True, True, False]
    assert path.read_bytes() == before
