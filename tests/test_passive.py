"""Fictional choice events. No tracker or production database access."""

from dataclasses import replace
from pathlib import Path

import pytest

from job_scout.calibration.passive import Event, label, partition, save
from job_scout.calibration.readiness import checks, performance


def example(key: int, day: int, positive: bool = True) -> Event:
    date = f"2026-01-{day:02d}"
    row = Event(
        str(key),
        key,
        key,
        1,
        date,
        date,
        "local",
        "interested" if positive else "not_interested",
        None,
    )
    label(row)
    row.snapshot = {
        "queue": "review" if key % 3 else "priority",
        "technical": {"skill:python": 1},
        "baselines": {"fit": 80 if positive else 40},
    }
    return row


@pytest.mark.parametrize(
    ("action", "reason"),
    [
        ("skipped", None),
        ("skipped", "timing"),
        ("dismissed", None),
        ("not_qualified", "eligibility"),
        ("not_qualified", "seniority"),
        ("unseen", None),
        ("revisit", None),
        ("not_interested", "eligibility"),
    ],
)
def test_no_implicit_negatives(action: str, reason: str | None) -> None:
    row = Event("e", 1, 1, 1, "a", "a", "local", action, reason)
    label(row)
    assert row.label is None and row.exclusion


def test_forward_groups_and_weighting() -> None:
    first = example(1, 1)
    early = example(2, 1, False)
    late = example(3, 3)
    duplicate = replace(late, group=1)
    cross = replace(late, group=2, target="technical")
    delayed = replace(example(4, 2), observed=late.at)
    rows = [late, early, delayed, first, cross, duplicate]
    assert partition(rows) == late.at
    assert [e.split for e in rows] == [
        "test",
        "train",
        "excluded",
        "train",
        "excluded",
        "excluded",
    ]
    assert early.weight == first.weight == 0.5 and not late.weight
    assert {e.group for e in rows if e.split == "test"}.isdisjoint(
        e.group for e in rows if e.split == "train"
    )


def test_ties_and_sample_gates() -> None:
    rows = [example(1, 1), example(2, 1, False)]
    assert "pair accuracy 0.500" in performance(rows, "constant")
    assert "pair accuracy 1.000 | nDCG@10 1.000" in performance(rows, "fit")
    assert "unavailable" in performance(rows[:1], "fit")
    assert checks(rows, [])
    train = [example(i, i % 10 + 1, bool(i % 2)) for i in range(100)]
    test = [
        replace(example(i, 15, bool(i % 2)), employer=i % 5) for i in range(100, 130)
    ]
    assert checks(train, test)
    assert not checks([replace(e, employer=e.job % 5) for e in train], test)


def test_private_export(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    folder = Path("private/passive")
    rows = [example(1, 1), example(2, 2)]
    partition(rows)
    save(folder, rows, "summary")
    snapshot = {p: p.read_bytes() for p in folder.iterdir()}
    save(folder, rows, "summary")
    assert all(
        p.read_bytes() == data and p.stat().st_mode & 0o077 == 0
        for p, data in snapshot.items()
    )
    content = (folder / "train.jsonl").read_text()
    assert "skill:python" in content
    assert all(
        k not in content
        for k in (
            "action",
            "reason",
            "employer",
            "baselines",
            "eligibility",
            "priority",
        )
    )
    assert len((folder / "train.jsonl").read_text().splitlines()) == 1
    assert len((folder / "test.jsonl").read_text().splitlines()) == 1
    Path("alias").symlink_to(folder, target_is_directory=True)
    with pytest.raises(ValueError):
        save(Path("alias"), rows, "summary")
