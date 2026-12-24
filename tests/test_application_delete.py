"""Exercise the removal dialog on disposable application records only."""

import runpy
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from application_bank import (
    SCHEMA,
    archive_application,
    dict_rows,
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
                (key, "Example", "Research", "Boston", "", day, "CV-X", stage)
                for key, day, stage in [
                    ("a", "2026-01-02", "Applied"),
                    ("b", "2026-01-01", "Rejected"),
                ]
            ],
        )
    return path


def render(bank: Path, clicks: set[str]) -> MagicMock:
    st = MagicMock()
    st.container.return_value.text_input.return_value = ""
    st.container.return_value.columns.return_value = [MagicMock() for _ in range(3)]
    for col in st.container.return_value.columns.return_value:
        col.selectbox.return_value = None
    st.session_state = {"section": "Applications"}
    st.dialog.return_value = lambda fn: fn
    st.columns.return_value = (MagicMock(), MagicMock())
    st.button.side_effect = lambda label, **kw: kw.get("key", label) in clicks
    with (
        patch.dict(sys.modules, {"streamlit": st}),
        patch("application_bank.DATABASE", bank),
    ):
        runpy.run_path(str(Path(__file__).parents[1] / "app.py"))
    return st


def test_cancel(bank: Path) -> None:
    before = bank.read_bytes()
    st = render(bank, {"delete_a", "Cancel"})
    st.warning.assert_called_once()
    st.rerun.assert_called_once()
    assert before == bank.read_bytes()


@pytest.mark.parametrize("identity", ["a", "b"])
def test_archive_and_recover(bank: Path, identity: str) -> None:
    before = visible_applications(bank)
    st = render(bank, {"delete_" + identity, "confirm_" + identity})
    st.rerun.assert_called_once()
    assert not archive_application(bank, identity)
    assert not archive_application(bank, "unknown")
    assert visible_applications(bank) == {
        k: v for k, v in before.items() if k != identity
    }
    refreshed = render(bank, set())
    refreshed.write.assert_called_once_with("Total applications: 1")
    assert refreshed.expander.call_count == 1
    with closing(sqlite3.connect(bank)) as db, db:
        assert dict_rows(db) == before
        assert db.execute("SELECT count(*) FROM archived_applications").fetchone() == (
            1,
        )
        db.execute("DELETE FROM archived_applications WHERE identity=?", (identity,))
    assert visible_applications(bank) == before


def test_failure_rolls_back(bank: Path) -> None:
    archive_application(bank, "a")
    with closing(sqlite3.connect(bank)) as db, db:
        db.execute("""CREATE TRIGGER failure AFTER INSERT ON archived_applications
            BEGIN SELECT RAISE(FAIL,'test error'); END""")
    st = render(bank, {"delete_b", "confirm_b"})
    st.error.assert_called_once()
    st.rerun.assert_not_called()
    assert list(visible_applications(bank)) == ["b"]
