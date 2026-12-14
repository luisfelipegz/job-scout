"""UTC age boundaries and evidence confidence."""

import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from job_scout import freshness

NOW = datetime(2026, 2, 15, tzinfo=UTC)


def evidence(
    hours: float, queue: str = "priority", confidence: str = "high"
) -> sqlite3.Row:
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    try:
        row: sqlite3.Row = db.execute(
            "select ? original,? queue,? confidence,'Greenhouse first_published' provenance,NULL last_published",
            ((NOW - timedelta(hours=hours)).isoformat(), queue, confidence),
        ).fetchone()
        return row
    finally:
        db.close()


@pytest.mark.parametrize(
    "hours,band,bonus",
    [
        (0, "urgent", 5),
        (24, "urgent", 5),
        (24.01, "very high", 4),
        (72, "very high", 4),
        (72.01, "high", 3),
        (168, "high", 3),
        (336, "moderate", 2),
        (720, "lower", 1),
        (721, "low", 0),
        (-1, "uncertain", 0),
    ],
)
def test_bands(hours: float, band: str, bonus: int) -> None:
    r = freshness.assess(evidence(hours), NOW, freshness.DEFAULT)
    assert (r.band, r.bonus, r.asap) == (band, bonus, 0 <= hours <= 72)


def test_confidence_and_configuration(tmp_path: Path) -> None:
    path = tmp_path / "freshness.toml"
    path.write_text("[freshness]\nmax_bonus=2.5\nasap_hours=12")
    policy = freshness.load(path)
    r = freshness.assess(evidence(13), NOW, policy)
    assert r.bonus == 2.5 and not r.asap
    assert not freshness.assess(evidence(1, "review"), NOW, policy).asap
    assert not freshness.assess(evidence(1, "audit"), NOW, policy).asap
    assert (
        freshness.assess(evidence(1, confidence="conflicting"), NOW, policy).bonus == 0
    )
    for field in (
        "max_bonus=11",
        "asap_hours=73",
        "max_bonus=nan",
        "asap_hours=true",
        "unknown=5",
    ):
        path.write_text("[freshness]\n" + field)
        with pytest.raises(ValueError):
            freshness.load(path)
