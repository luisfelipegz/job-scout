"""Stage changes use disposable SQLite files and a mocked dialog."""

import runpy
import sqlite3
import sys
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from application_bank import (
    EDIT_STAGES,
    SCHEMA,
    application_progress,
    archive_application,
    group_applications,
    history,
    progress_date,
    stage_events,
    update_stage,
    visible_applications,
)


@pytest.fixture
def bank(tmp_path: Path) -> Path:
    path = tmp_path / "bank.sqlite3"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(SCHEMA)
        db.executemany(
            "INSERT INTO applications VALUES(?,?,?,?,?,?,?,?)",
            [
                (key, "Example", "Engineer", "Chicago", "", day, "CV-X", stage)
                for key, day, stage in [
                    ("a", "2024-02-01", "Applied"),
                    ("b", "2024-01-01", "Rejected"),
                    ("c", "2023-01-01", "On hold"),
                ]
            ],
        )
    return path


def events(path: Path) -> list[tuple[str, str, str, str]]:
    with closing(sqlite3.connect(path)) as db:
        return db.execute(
            "SELECT identity,previous_stage,new_stage,recorded_at FROM stage_history ORDER BY id"
        ).fetchall()


def test_transitions(bank: Path) -> None:
    start = datetime.now(UTC).replace(microsecond=0)
    original = visible_applications(bank)
    before = bank.read_bytes()
    assert not update_stage(bank, "a", "Applied", "Applied")
    assert before == bank.read_bytes()
    assert update_stage(bank, "a", "Applied", "Rejected")
    assert not update_stage(bank, "a", "Applied", "Rejected")
    assert [len(g) for g in group_applications(history(bank))] == [0, 2, 1]
    assert update_stage(bank, "a", "Rejected", "HR Screening")
    assert [len(g) for g in group_applications(history(bank))] == [1, 1, 1]
    assert history(bank) == [
        (*original["a"][:-1], "HR Screening"),
        original["b"],
        original["c"],
    ]
    assert [e[:3] for e in events(bank)] == [
        ("a", "Applied", "Rejected"),
        ("a", "Rejected", "HR Screening"),
    ]
    assert all(
        start <= datetime.fromisoformat(e[3]).replace(tzinfo=UTC) <= datetime.now(UTC)
        for e in events(bank)
    )


@pytest.mark.parametrize("stage", EDIT_STAGES)
def test_stage_groups(bank: Path, stage: str) -> None:
    update_stage(bank, "c", "On hold", stage)
    groups = group_applications(history(bank))
    category = 2 if stage in {"Offer", "Withdrawn"} else 1 if stage == "Rejected" else 0
    assert visible_applications(bank)["c"] in groups[category]
    assert events(bank)[0][1] == "On hold"


def test_invalid_missing_archived_stale(bank: Path) -> None:
    archive_application(bank, "b")
    before = bank.read_bytes()
    for key, current, new in [
        ("a", "Applied", "Invalid"),
        ("a", "Applied", None),
        ("a", "Offer", "Withdrawn"),
        ("b", "Rejected", "Offer"),
        ("missing", "Applied", "Rejected"),
    ]:
        with pytest.raises(ValueError):
            update_stage(bank, key, current, new)
    assert before == bank.read_bytes()


def render(path: Path, action: str) -> MagicMock:
    st = MagicMock()
    st.container.return_value.text_input.return_value = ""
    st.container.return_value.columns.return_value = [MagicMock() for _ in range(3)]
    for col in st.container.return_value.columns.return_value:
        col.selectbox.return_value = None
    st.session_state = {"section": "Applications"}
    st.dialog.return_value = lambda fn: fn
    st.button.side_effect = lambda label, **kw: kw.get("key") == "edit_a"
    st.form_submit_button.side_effect = lambda label, **kw: label == action
    st.selectbox.return_value = "Rejected"
    st.columns.return_value = MagicMock(), MagicMock()
    with (
        patch.dict(sys.modules, {"streamlit": st}),
        patch("application_bank.DATABASE", path),
    ):
        runpy.run_path(str(Path(__file__).parents[1] / "app.py"))
    return st


def test_dialog(bank: Path) -> None:
    before = bank.read_bytes()
    st = render(bank, "Cancel")
    st.rerun.assert_called_once()
    assert bank.read_bytes() == before
    st = render(bank, "Save Stage")
    st.selectbox.assert_called_once_with("New stage", EDIT_STAGES, index=0)
    st.rerun.assert_called_once()
    assert st.session_state["stage_result"] == "Stage updated."
    assert visible_applications(bank)["a"][-1] == "Rejected"


def test_rollback(bank: Path) -> None:
    update_stage(bank, "b", "Rejected", "Offer")
    old = events(bank)
    with closing(sqlite3.connect(bank)) as db, db:
        db.execute("""CREATE TRIGGER failure AFTER INSERT ON stage_history
        BEGIN SELECT RAISE(FAIL,'simulated failure'); END""")
    st = render(bank, "Save Stage")
    st.error.assert_called_once()
    st.rerun.assert_not_called()
    assert visible_applications(bank)["a"][-1] == "Applied"
    assert events(bank) == old


def test_progress_in_cards(bank: Path) -> None:
    update_stage(bank, "a", "Applied", "HR Screening")
    update_stage(bank, "a", "HR Screening", "Rejected")
    with closing(sqlite3.connect(bank)) as db, db:
        db.execute(
            "UPDATE stage_history SET recorded_at='2024-02-0'||(id+1)||' 03:04:05'"
        )
    before = bank.read_bytes()
    st = render(bank, "Cancel")
    messages = [call.args[0] for call in st.markdown.call_args_list]
    assert messages.count("**Application Progress**") == 3
    left, right = st.columns.return_value
    timeline = [
        (":green[✓] **Applied**", "Feb 1, 2024"),
        (":green[✓] **HR Screening**", "Feb 1, 2024"),
        (":red[✕] **Rejected**", "Feb 2, 2024"),
    ]
    assert [c.args[0] for c in left.markdown.call_args_list[:3]] == [
        row[0] for row in timeline
    ]
    assert [c.args[0] for c in right.markdown.call_args_list[:3]] == [
        row[1] for row in timeline
    ]
    assert all(
        c.kwargs == {"width": "stretch", "text_alignment": "right"}
        for c in right.markdown.call_args_list
    )
    assert before == bank.read_bytes()
    update_stage(bank, "a", "Rejected", "HR Screening")
    visible = visible_applications(bank)
    progress = application_progress(visible["a"], stage_events(bank, visible)["a"])
    assert progress[:3] == timeline
    assert len(progress) == 4 and progress[-1][0] == timeline[1][0]
    archive_application(bank, "a")
    assert not stage_events(bank, visible_applications(bank))


def test_snapshot_progress(bank: Path) -> None:
    visible = visible_applications(bank)
    assert not stage_events(bank, visible)
    assert application_progress(visible["a"], []) == [
        (":green[✓] **Applied**", "Feb 1, 2024")
    ]
    assert application_progress(visible["b"], []) == [
        (":green[✓] **Applied**", "Jan 1, 2024"),
        (":red[✕] **Rejected** · *Current snapshot*", "Date unknown"),
    ]
    missing = application_progress(("", "", "", "", "", "", "On hold"), [])
    assert missing == [(":gray[•] **On hold** · *Current snapshot*", "Date unknown")]
    update_stage(bank, "c", "On hold", "Offer")
    visible = visible_applications(bank)
    progress = application_progress(visible["c"], stage_events(bank, visible)["c"])
    assert progress[1] == (":gray[•] **On hold** · *Prior snapshot*", "Date unknown")
    assert progress[2][0] == ":blue[★] **Offer**"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("2026-12-24", "Dec 24, 2026"),
        ("2026-12-24 05:59:59", "Dec 23, 2026"),
        ("2026-12-24 06:00:00", "Dec 24, 2026"),
        ("2026-07-01T05:00:00Z", "Jul 1, 2026"),
        ("2026-07-01T00:30:00-04:00", "Jun 30, 2026"),
        ("", "Date unknown"),
        (None, "Date unknown"),
    ],
)
def test_progress_date(value: str | None, expected: str) -> None:
    assert progress_date(value) == expected
