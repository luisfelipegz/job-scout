"""Application filters operate on in-memory rows, including historical values."""

import runpy
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from application_bank import (
    CV_LABELS,
    EDIT_STAGES,
    Record,
    application_locations,
    filter_applications,
    group_applications,
)

ROWS: list[Record] = [
    (
        "Quantum",
        "Researcher",
        "New York City / NY",
        "",
        "2026-12-24",
        "CV-QUANT-01",
        "Applied",
    ),
    (
        "Example",
        "Quant Research",
        "New York, NY, USA",
        "",
        "2026-12-23",
        "CV-QUANT-01",
        "Rejected",
    ),
    ("Example", "Writer", "", "", "2026-12-22", "", "On hold"),
    ("Example", "Editor", "USA", "", "2026-12-21", "CV-X", "Offer"),
    ("Example", "Editor", "Canada", "", "2026-12-20", "CV-X", "Withdrawn"),
]


def test_partial_search_and_combined_filters() -> None:
    assert filter_applications(ROWS, "  ") == ROWS
    assert filter_applications(ROWS, "QuAn") == ROWS[:2]
    assert filter_applications(ROWS, "ANTUM") == ROWS[:1]
    assert filter_applications(ROWS, "nt res") == ROWS[1:2]
    args = ("research", "Applied", "CV-QUANT-01", "New York, NY, USA")
    assert filter_applications(ROWS, *args) == ROWS[:1]
    for i, other in enumerate(["writer", "Offer", "CV-X", "Chicago, IL, USA"]):
        changed = list(args)
        changed[i] = other
        assert not filter_applications(ROWS, *changed)
    assert group_applications(filter_applications(ROWS, "quant")) == (
        ROWS[:1],
        ROWS[1:2],
        [],
    )
    assert group_applications(ROWS)[2] == ROWS[2:]
    assert filter_applications(ROWS, cv="") == ROWS[2:3]
    assert filter_applications(ROWS, cv="CV-X") == ROWS[3:]


@pytest.mark.parametrize("stage", [*EDIT_STAGES, "Interview", "On hold"])
def test_current_stage(stage: str) -> None:
    row: Record = (*ROWS[0][:-1], stage)
    assert filter_applications([row], stage=stage) == [row]
    if stage != "Applied":
        assert not filter_applications([row], stage="Applied")


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("New York City / NY", "New York, NY, USA"),
        ("New York, NY, USA", "New York, NY, USA"),
        ("Chicago / IL", "Chicago, IL, USA"),
        ("Chicago, IL, USA", "Chicago, IL, USA"),
        ("USA", "Unspecified city, USA"),
        ("", "Unspecified location"),
        ("N/A", "Unspecified location"),
        ("Toronto / Canada", "Toronto, Canada"),
        ("Canada", "Unspecified city, Canada"),
        ("Paris / France\nChicago / IL", "Paris, France"),
    ],
)
def test_locations(raw: str, expected: str) -> None:
    assert expected in application_locations(raw)


@pytest.mark.parametrize("query", ["research", "absent"])
def test_controls_and_counts(query: str) -> None:
    st = MagicMock()
    st.session_state = {
        "section": "Applications",
        "bank_search": query,
        "bank_stage": "Rejected",
        "bank_cv": "CV-QUANT-01",
        "bank_location": "New York, NY, USA",
    }
    controls = st.container.return_value
    controls.text_input.return_value = query
    cols = [MagicMock() for _ in range(3)]
    controls.columns.return_value = cols
    for col in cols:
        col.selectbox.side_effect = lambda label, options, **kw: st.session_state[
            kw["key"]
        ]
    st.columns.return_value = MagicMock(), MagicMock()
    st.button.return_value = False
    with (
        patch.dict(sys.modules, {"streamlit": st}),
        patch(
            "application_bank.visible_applications",
            return_value={str(i): r for i, r in enumerate(ROWS)},
        ),
        patch(
            "application_bank.stage_events",
            return_value={"1": [("Applied", "Rejected", "2026-12-24 10:00:00")]},
        ),
        patch("sqlite3.connect", side_effect=AssertionError),
    ):
        runpy.run_path(str(Path(__file__).parents[1] / "app.py"))
    assert controls.text_input.call_args.kwargs["live"]
    stage, cv, location = [col.selectbox.call_args for col in cols]
    assert "On hold" in stage.args[1]
    assert [cv.kwargs["format_func"](key) for key in [*CV_LABELS, "CV-X", ""]] == [
        "Quant",
        "ML",
        "Research",
        "Data Science",
        "General",
        "CV-X",
        "Unspecified CV",
    ]
    assert location.args[1].count("New York, NY, USA") == 1
    assert "Unspecified location" in location.args[1]
    st.write.assert_any_call("Total applications: 5")
    st.subheader.assert_any_call(":green[✓] Active Applications (0)", anchor=False)
    st.subheader.assert_any_call(
        f":red[✕] Rejected Applications ({int(query == 'research')})", anchor=False
    )
    if query == "absent":
        st.write.assert_any_call("No matching applications.")
    reset = next(c for c in st.button.call_args_list if c.args[0] == "Clear Filters")
    reset.kwargs["on_click"]()
    assert st.session_state == {
        "section": "Applications",
        "bank_search": "",
        "bank_stage": None,
        "bank_cv": None,
        "bank_location": None,
    }
