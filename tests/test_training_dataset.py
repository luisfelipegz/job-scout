import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

import training_dataset as td

BODY = "Required qualifications: Python programming and data analysis. " * 6


def event(
    i: int, rating: int, group: int | None, text: str = BODY, eligibility: bool = False
) -> td.Event:
    return td.Event(
        "fixture",
        str(i),
        rating,
        i if group else None,
        group,
        description=text,
        eligibility_only=eligibility,
    )


def test_four_grades_and_identity() -> None:
    rows = td.reconcile([event(i + 10, i, i + 1) for i in range(4)])["examples"]
    assert [(r["rating"], r["job"], r["group"]) for r in rows] == [
        (i, i + 10, i + 1) for i in range(4)
    ]
    assert all(r["requirements"] and r["missing"]["review_date"] for r in rows)
    with pytest.raises(ValueError):
        event(1, 4, 1)


def test_conflicts_and_exclusions() -> None:
    out = td.reconcile(
        [
            event(1, 0, 1, eligibility=True),
            event(2, 3, 1),
            event(3, 1, 3),
            event(4, 2, 3),
            event(5, 3, None),
            event(6, 1, 6, ""),
        ]
    )
    assert [r["job"] for r in out["examples"]] == [2]
    assert [r["job"] for r in out["conflicts"]] == [3, 4]
    assert {r["reason"] for r in out["excluded"]} == {
        "eligibility_only",
        "unlinked",
        "no_usable_snapshot",
    }


def test_review_text_and_groups() -> None:
    out = td.reconcile(
        [event(1, 2, 1), event(2, 2, 1, BODY + "later"), event(3, 2, 3, BODY.upper())]
    )
    first, other = out["examples"]
    assert first["description"] == BODY
    assert first["description_group"] == other["description_group"]
    assert out["duplicates"][0]["description"] == BODY + "later"


def test_read_only(tmp_path: Path) -> None:
    path = tmp_path / "snapshot.db"
    path.touch()
    with (
        closing(td.read_db(path)) as db,
        pytest.raises(sqlite3.OperationalError, match="readonly"),
    ):
        db.execute("CREATE TABLE forbidden(id)")
    assert path.read_bytes() == b""


def test_repeat_build(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = tmp_path / td.HUMAN
    source.parent.mkdir()
    source.write_text("input")
    monkeypatch.setattr(td, "ROOT", tmp_path)
    monkeypatch.setattr(td, "events", lambda root: [event(1, 0, 1)])
    monkeypatch.setattr(td, "load_skills", list)
    td.build()
    files = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    td.build()
    assert files == {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    assert source.read_text() == "input"
    assert json.loads(next(tmp_path.rglob("manifest.json")).read_text())["labels"] == {
        "0": 1
    }
