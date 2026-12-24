"""Exercise the dialog without loading Streamlit or opening the private database."""

import runpy
import sqlite3
import sys
from datetime import date
from pathlib import Path
from unittest.mock import MagicMock, call, patch

import pytest

from application_bank import PossibleDuplicate, save_application


def dialog(
    action: str,
    *,
    company: str = "Example",
    position: str = "Engineer",
    url: str = "",
    applied: bool = True,
    failure: Exception | None = None,
    validate: bool = False,
) -> MagicMock:
    st = MagicMock()
    st.container.return_value.text_input.return_value = ""
    st.container.return_value.columns.return_value = [MagicMock() for _ in range(3)]
    for col in st.container.return_value.columns.return_value:
        col.selectbox.return_value = None
    st.session_state = {"section": "Applications"}
    st.dialog.return_value = lambda fn: fn
    st.button.side_effect = lambda label, **kw: label == "+ Add Application"
    st.text_input.side_effect = [company, position, "", url]
    st.date_input.return_value = date.today() if applied else None
    st.form_submit_button.side_effect = lambda label, **kw: label == action
    st.columns.return_value = (MagicMock(), MagicMock())
    with (
        patch.dict(sys.modules, {"streamlit": st}),
        patch("application_bank.visible_applications", return_value={}),
        patch(
            "application_bank.save_application",
            side_effect=save_application if validate else failure,
        ) as save,
        patch(
            "sqlite3.connect", side_effect=AssertionError("Unexpected database access")
        ),
    ):
        runpy.run_path(str(Path(__file__).parents[1] / "app.py"))
    st.persist = save
    return st


def test_save_fields_and_defaults() -> None:
    st = dialog("Save")
    st.dialog.assert_any_call("Add Application")
    assert (
        st.button.call_args_list.count(call("+ Add Application", type="primary")) == 1
    )
    assert [c.args[0] for c in st.text_input.call_args_list] == [
        "Company *",
        "Position *",
        "Location",
        "Job URL",
    ]
    st.date_input.assert_called_once_with("Date Applied *", value=date.today())
    assert st.selectbox.call_args_list == [
        call(
            "CV Used",
            ["Quant", "ML", "Research", "Data Science", "General"],
            index=None,
        ),
        call(
            "Stage",
            [
                "Applied",
                "Online Assessment",
                "Interview",
                "Offer",
                "Rejected",
                "Withdrawn",
            ],
        ),
    ]
    st.persist.assert_called_once()
    st.rerun.assert_called_once()
    st.success.assert_called_once_with("Application saved.")


@pytest.mark.parametrize(
    "company,position,url,applied",
    [
        (" ", "Engineer", "", True),
        ("Example", "", "", True),
        ("Example", "Engineer", "", False),
        ("Example", "Engineer", "invalid", True),
        ("Example", "Engineer", "https://[", True),
    ],
)
def test_save_validation(company: str, position: str, url: str, applied: bool) -> None:
    st = dialog(
        "Save",
        company=company,
        position=position,
        url=url,
        applied=applied,
        validate=True,
    )
    st.error.assert_called_once()
    st.success.assert_not_called()


def test_cancel_dismisses_without_validation() -> None:
    st = dialog("Cancel", company="")
    st.rerun.assert_called_once()
    st.error.assert_not_called()
    st.persist.assert_not_called()
    st.success.assert_not_called()


def test_error_keeps_dialog_open() -> None:
    st = dialog("Save", failure=sqlite3.OperationalError("locked"))
    st.error.assert_called_once()
    st.rerun.assert_not_called()
    st.success.assert_not_called()


def test_duplicate_requires_confirmation() -> None:
    st = dialog("Save", failure=PossibleDuplicate("Possible repeat"))
    st.warning.assert_called_once()
    assert "repeat_application" in st.session_state
    st.rerun.assert_not_called()
    st.success.assert_not_called()
