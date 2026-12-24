"""Edit only disposable databases. Exercise dialogs without a server."""

import runpy
import sqlite3
import sys
from contextlib import closing
from datetime import date
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from application_bank import (
    SCHEMA,
    application_progress,
    archive_application,
    filter_applications,
    stage_events,
    update_application,
    update_stage,
    visible_applications,
)

LINKS = "https://example.org/a\nhttps://example.org/b"
DAY = date(2024, 1, 1)


@pytest.fixture
def bank(tmp_path: Path) -> Path:
    path = tmp_path / "copy.sqlite3"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(SCHEMA)
        for key in ("a", "b"):
            db.execute(
                "INSERT INTO applications VALUES(?,?,?,?,?,?,?,?)",
                (
                    key,
                    "Company",
                    key,
                    "Boston / MA",
                    LINKS,
                    DAY.isoformat(),
                    "Legacy",
                    "Applied",
                ),
            )
    update_stage(path, "a", "Applied", "HR Screening")
    return path


def test_metadata_and_history(bank: Path) -> None:
    before = visible_applications(bank)
    history = stage_events(bank, before)
    links = LINKS.replace("/a", "/new")
    assert update_application(
        bank,
        "a",
        before["a"],
        "Firm",
        "Analyst",
        "Chicago / IL",
        links,
        date(2023, 12, 30),
        "CV-DS-01",
    )
    after = visible_applications(bank)
    assert list(after) == ["b", "a"] and after["b"] == before["b"]
    assert after["a"] == (
        "Firm",
        "Analyst",
        "Chicago / IL",
        links,
        "2023-12-30",
        "CV-DS-01",
        "HR Screening",
    )
    assert history == stage_events(bank, after)
    assert application_progress(after["a"], history["a"])[0][1] == "Dec 30, 2023"
    assert filter_applications(
        list(after.values()), "analyst", "HR Screening", "CV-DS-01", "Chicago, IL, USA"
    ) == [after["a"]]
    with pytest.raises(ValueError, match="changed"):
        update_application(bank, "a", before["a"], "Stale", "a", "", LINKS, DAY, None)
    archive_application(bank, "a")
    with pytest.raises(ValueError, match="removed"):
        update_application(bank, "a", after["a"], "Lost", "a", "", LINKS, DAY, None)
    with closing(sqlite3.connect(bank)) as db:
        assert db.execute(
            "SELECT * FROM applications WHERE identity='a'"
        ).fetchone() == ("a", *after["a"])


@pytest.mark.parametrize(
    ("company", "role", "day", "url"),
    [
        (" ", "a", DAY, LINKS),
        ("Firm", "", DAY, LINKS),
        ("Firm", "a", None, LINKS),
        ("Firm", "a", DAY, LINKS + "\nbad"),
        ("company", "B", DAY, LINKS),
    ],
)
def test_invalid_or_duplicate(
    bank: Path, company: str, role: str, day: date | None, url: str
) -> None:
    original = visible_applications(bank)
    with pytest.raises(ValueError):
        update_application(bank, "a", original["a"], company, role, "", url, day, None)
    assert visible_applications(bank) == original


def dialog(bank: Path, action: str, company: str = "Updated") -> MagicMock:
    st = MagicMock()
    st.session_state = {"section": "Applications"}
    st.dialog.return_value = lambda fn: fn
    st.button.side_effect = lambda label, **kw: kw.get("key") == "edit_details_a"
    st.columns.return_value = MagicMock(), MagicMock()
    controls = st.container.return_value
    controls.text_input.return_value = ""
    controls.columns.return_value = [MagicMock() for _ in range(3)]
    for col in controls.columns.return_value:
        col.selectbox.return_value = None
    st.text_input.side_effect = lambda label, value: (
        company if label == "Company *" else value
    )
    st.text_area.return_value = LINKS
    st.date_input.return_value = DAY
    st.selectbox.side_effect = lambda label, options, **kw: options[kw["index"]]
    st.form_submit_button.side_effect = lambda label, **kw: label == action
    with (
        patch.dict(sys.modules, {"streamlit": st}),
        patch("application_bank.DATABASE", bank),
    ):
        runpy.run_path(str(Path(__file__).parents[1] / "app.py"))
    return st


def test_cancel_noop_and_save(bank: Path) -> None:
    original = bank.read_bytes()
    dialog(bank, "Cancel").rerun.assert_called_once()
    assert (
        dialog(bank, "Save Changes", "Company").session_state["details_result"]
        == "No changes made."
    )
    assert bank.read_bytes() == original
    st = dialog(bank, "Save Changes")
    st.rerun.assert_called_once()
    assert st.text_area.call_args.kwargs["value"] == LINKS
    assert [c.args[0] for c in st.selectbox.call_args_list] == ["CV Used"]
    assert st.selectbox.call_args.kwargs["format_func"]("CV-ML-01") == "ML"
    assert visible_applications(bank)["a"] == (
        "Updated",
        "a",
        "Boston / MA",
        LINKS,
        DAY.isoformat(),
        "Legacy",
        "HR Screening",
    )
    assert st.session_state["details_result"] == "Application updated."


def test_failed_saves_keep_dialog(bank: Path) -> None:
    before = visible_applications(bank)
    with closing(sqlite3.connect(bank)) as db, db:
        db.execute("""CREATE TRIGGER fail AFTER UPDATE ON applications
        BEGIN SELECT RAISE(FAIL,'simulated failure'); END""")
    for company in ("", "Changed"):
        st = dialog(bank, "Save Changes", company)
        st.error.assert_called_once()
        st.rerun.assert_not_called()
        assert visible_applications(bank) == before
        assert "details_result" not in st.session_state
