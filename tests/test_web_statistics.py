"""Statistics rendering with disposable records and no Streamlit server."""

import json
import runpy
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from application_bank import SCHEMA, archive_application


@pytest.mark.parametrize("empty", [False, True])
def test_statistics(tmp_path: Path, empty: bool) -> None:
    apps, leads = tmp_path / "apps.db", tmp_path / "leads.db"
    with closing(sqlite3.connect(apps)) as db, db:
        db.execute(SCHEMA)
        if not empty:
            db.executemany(
                "INSERT INTO applications VALUES(?,?,?,?,?,?,?,?)",
                [
                    (
                        str(i),
                        employer,
                        f"Role {i}",
                        location,
                        "",
                        "2026-01-01",
                        "",
                        stage,
                    )
                    for i, (employer, location, stage) in enumerate(
                        [
                            ("Acme", "Remote", "HR Screening"),
                            ("Acme", "Remote", "Rejected"),
                            ("Example", "CA", "HR Screening"),
                            ("Hidden", "Hidden", "Applied"),
                        ]
                    )
                ],
            )
    if not empty:
        assert archive_application(apps, "3")
    with closing(sqlite3.connect(leads)) as db, db:
        db.execute("CREATE TABLE leads(fields TEXT, application_ref TEXT)")
        if not empty:
            base = {
                "Employer": "Acme",
                "Location": "Remote",
                "Lead status": "New",
                "Application queue": "Apply today",
                "Archive reason": "",
                "Archived UTC": "",
            }
            for extra, ref in [
                ({}, None),
                ({"Web queue": "Review", "Location": "CA"}, None),
                (
                    {
                        "Application queue": "Worth reviewing",
                        "Employer": "Example",
                        "Location": "",
                    },
                    None,
                ),
                ({"Archived UTC": "2026-01-02"}, None),
                ({"Archive reason": "Old"}, None),
                ({"Application queue": "Archived"}, None),
                ({"Lead status": "Archived"}, "a"),
                ({"Lead status": "Dismissed"}, None),
                ({"Lead status": "Applied"}, None),
                ({}, "b"),
                ({"Application queue": ""}, None),
            ]:
                db.execute(
                    "INSERT INTO leads VALUES(?,?)", (json.dumps(base | extra), ref)
                )

    before = [p.read_bytes() for p in (apps, leads)]
    st = MagicMock()
    st.session_state = {"section": "Statistics"}
    metrics = [MagicMock() for _ in range(4)]
    st.columns.side_effect = lambda n, **kw: (
        metrics if n == 4 else [MagicMock(), MagicMock()]
    )
    recommendation = {
        "Skill": "CUDA",
        "Jobs": 2,
        "Required": 1,
        "Practical": "Basic",
        "Action": "Improve",
    }
    with (
        patch.dict(sys.modules, {"streamlit": st}),
        patch(
            "subprocess.run",
            return_value=MagicMock(
                stdout=json.dumps(
                    {
                        "used": {},
                        "missing": {},
                        "rows": [] if empty else [recommendation],
                    }
                )
            ),
        ) as worker,
        patch("application_bank.DATABASE", apps),
        patch("lead_bank.LEADS", leads),
        patch("sqlite3.connect", wraps=sqlite3.connect) as connect,
    ):
        runpy.run_path(str(Path(__file__).parents[1] / "app.py"))
    worker.assert_called_once()
    assert worker.call_args.args[0][-1] == "web_recommendations.py"
    st.subheader.assert_any_call("Recommended Skills", anchor=False)
    assert [c.args[0] for c in connect.call_args_list] == [
        p.as_uri() + "?mode=ro" for p in (apps, apps, leads)
    ]
    assert before == [p.read_bytes() for p in (apps, leads)]
    st.metric.assert_called_once_with("Total applications", 0 if empty else 3)
    assert [col.metric.call_args.args[1] for col in metrics] == (
        [0] * 4 if empty else [11, 1, 2, 4]
    )
    if empty:
        st.table.assert_not_called()
        return
    st.table.assert_called_with([recommendation], hide_index=True, border="horizontal")
    tables = {
        next(iter(rows[0])): {next(iter(r.values())): r["Count"] for r in rows}
        for rows in (c.args[0] for c in st.table.call_args_list[:-1])
    }
    assert tables == {
        "Current stage": {"HR Screening": 2, "Rejected": 1},
        "Top employers": {"Acme": 2, "Example": 1},
        "Top employers among active leads": {"Acme": 2, "Example": 1},
        "Applications": {"Remote": 2, "CA": 1},
        "Active leads": {"Remote": 1, "CA": 1, "Not specified": 1},
    }
    st.caption.assert_any_call("4 other leads outside the active queues and archive.")
