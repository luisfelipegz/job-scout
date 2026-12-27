"""Local Web leads and one-time private snapshot import."""

import json
import runpy
import sqlite3
import sys
from contextlib import closing
from datetime import date
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from application_bank import SCHEMA, save_application, visible_applications
from lead_bank import (
    ARCHIVE_REASONS,
    FEEDBACK,
    HEADERS,
    RATINGS,
    Lead,
    apply_lead,
    archive_lead,
    feedback_text,
    import_leads,
    lead_entry,
    queues,
    save_feedback,
    search_leads,
    update_lead,
)


def lead(key: int, queue: str, status: str = "New") -> Lead:
    return dict.fromkeys(HEADERS, "") | {
        "Job Scout ID": str(key),
        "Application queue": queue,
        "Lead status": status,
        "Daily rank": str(key),
        "Queue": "Review",
        "Employer": "Example",
        "Job title": "Scientist",
        "Application URL": "https://example.org/jobs/1",
        "Location": "Chicago / IL",
        "Suggested CV": "Machine Learning",
        "Qualification check": "Verify specialty",
        "Feedback / Rejection Reason": "Personal note",
    }


@pytest.fixture
def files(tmp_path: Path) -> tuple[Path, Path, Path]:
    source, target, legacy = (
        tmp_path / name for name in ("export.json", "web.db", "legacy.db")
    )
    with closing(sqlite3.connect(legacy)) as db, db:
        db.execute("CREATE TABLE sheet_sync(state TEXT)")
        db.execute(
            "INSERT INTO sheet_sync VALUES(?)",
            (json.dumps({"links": {"8": {"row": 17}}}),),
        )
    leads = [
        lead(2, "High priority")
        | {
            "Job title": "Research Engineer",
            "Application URL": "https://example.org/jobs/2",
        },
        lead(1, "Apply today"),
        lead(3, "Worth reviewing")
        | {
            "Job title": "Applied Scientist",
            "Application URL": "https://example.org/jobs/3",
        },
        lead(4, "Archived"),
        lead(5, "Apply today", "Applied"),
        lead(6, "High priority", "Dismissed"),
        lead(7, "Unknown"),
        lead(8, "High priority"),
        lead(9, "High priority") | {"Archived UTC": "2026-01-01"},
        lead(10, "High priority", "Unclear"),
    ]
    source.write_text(json.dumps([HEADERS, *[list(row.values()) for row in leads]]))
    return source, target, legacy


def test_round_trip(files: tuple[Path, Path, Path]) -> None:
    source, target, legacy = files
    before = legacy.read_bytes()
    assert import_leads(*files) == 10
    saved = target.read_bytes()
    assert import_leads(*files) == 0
    groups = queues(target)
    assert {k: [row["Job Scout ID"] for row in v] for k, v in groups.items()} == {
        "Priority": ["1", "2"],
        "Review": ["3"],
        "Unclassified": ["7", "10"],
    }
    with closing(sqlite3.connect(target)) as db:
        stored = {
            k: json.loads(v) for k, v in db.execute("SELECT job_id,fields FROM leads")
        }
        assert json.loads(
            db.execute("SELECT application_ref FROM leads WHERE job_id=8").fetchone()[0]
        ) == {"row": 17}
    for row in json.loads(source.read_text())[1:]:
        assert stored[int(row[0])] == dict(zip(HEADERS, row, strict=True))
    assert legacy.read_bytes() == before and target.read_bytes() == saved


def test_duplicate_and_changed_snapshot(files: tuple[Path, Path, Path]) -> None:
    source, target, _ = files
    import_leads(*files)
    before = target.read_bytes()
    rows = json.loads(source.read_text())
    source.write_text(json.dumps([*rows, rows[1]]))
    with pytest.raises(ValueError, match="duplicate"):
        import_leads(*files)
    rows[1][16] = ""
    source.write_text(json.dumps(rows))
    with pytest.raises(ValueError, match="differs"):
        import_leads(*files)
    assert target.read_bytes() == before


def test_details() -> None:
    label, details = lead_entry(
        lead(1, "High priority") | {"Notes": "Test note"}, "Priority"
    )
    assert "Priority" in label and "Scientist" in label
    assert "**Notes:** Test note" in details and "My Feedback" not in details
    assert "**Location:** Chicago, IL, USA" in details
    assert "**Suggested CV:** ML" in details
    assert "[Open](https://example.org/jobs/1)" in details
    assert "**Qualification Concerns:** Verify specialty" in details
    assert "Job Scout ID" not in details


def test_page(files: tuple[Path, Path, Path]) -> None:
    import_leads(*files)
    st = MagicMock()
    st.session_state = {"section": "Job Discovery"}
    st.text_input.return_value = ""
    st.button.return_value = False
    st.columns.return_value = MagicMock(), MagicMock()
    with (
        patch.dict(sys.modules, {"streamlit": st}),
        patch("gmail_auth.connected", return_value=False),
        patch("lead_bank.queues", return_value=queues(files[1])),
        patch("sqlite3.connect", side_effect=AssertionError),
    ):
        runpy.run_path(str(Path(__file__).parents[1] / "app.py"))
    assert [c.args[0] for c in st.button.call_args_list] == [
        "Home",
        "Applications",
        "Job Discovery",
        "Skills",
        "Statistics",
        "Discover More Jobs",
        "Retrain Neural Network",
        "Connect Gmail",
        "Apply",
        "Edit",
        "Archive",
        "Edit Feedback",
        "Apply",
        "Edit",
        "Archive",
        "Edit Feedback",
        "Apply",
        "Edit",
        "Archive",
        "Edit Feedback",
    ]
    assert st.expander.call_count == 3
    st.warning.assert_called_once()


def test_sheet_null_cells(files: tuple[Path, Path, Path]) -> None:
    source, target, _ = files
    rows = json.loads(source.read_text())
    rows[1][16] = None
    rows[1][19] = None
    source.write_text(json.dumps(rows))
    import_leads(*files)
    _, details = lead_entry(queues(target)["Priority"][1], "Priority")
    assert not feedback_text(queues(target)["Priority"][1])
    assert "**Suggested CV:** —" in details


def edit(path: Path, row: Lead, group: str = "Review") -> bool:
    return update_lead(
        path,
        row,
        company="New employer",
        position="Role",
        location="Boston",
        url="https://example.org/new",
        cv="Quant",
        group=group,
        notes="New note",
        concerns="New concern",
    )


def test_save_by_id_and_preserve_decisions(files: tuple[Path, Path, Path]) -> None:
    _, path, _ = files
    import_leads(*files)
    original = queues(path)["Priority"][0]
    with closing(sqlite3.connect(path)) as db:
        others = db.execute("SELECT * FROM leads WHERE job_id<>1").fetchall()
    assert edit(path, original)
    result = queues(path)
    assert len(result["Review"]) == 2 and len(result["Priority"]) == 1
    saved = result["Review"][0]
    assert saved == original | {
        "Employer": "New employer",
        "Job title": "Role",
        "Location": "Boston",
        "Application URL": "https://example.org/new",
        "Suggested CV": "Quant",
        "Web queue": "Review",
        "Notes": "New note",
        "Qualification check": "New concern",
    }
    with pytest.raises(ValueError, match="changed"):
        edit(path, original)
    assert edit(path, saved, "Priority")
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT * FROM leads WHERE job_id<>1").fetchall() == others
        for key in [4, 5, 6, 7, 8, 9, 10]:
            row = json.loads(
                db.execute(
                    "SELECT fields FROM leads WHERE job_id=?", (key,)
                ).fetchone()[0]
            )
            with pytest.raises(ValueError):
                edit(path, row)


@pytest.mark.parametrize("action", ["Cancel", "Save Changes"])
def test_edit_dialog(files: tuple[Path, Path, Path], action: str) -> None:
    _, path, _ = files
    import_leads(*files)
    before = path.read_bytes()
    st = MagicMock()
    st.session_state = {"section": "Job Discovery"}
    st.text_input.return_value = ""
    st.dialog.return_value = lambda fn: fn
    st.columns.return_value = MagicMock(), MagicMock()
    st.button.side_effect = lambda label, **kw: kw.get("key") == "edit_lead_1"
    st.form_submit_button.side_effect = lambda label, **kw: label == action
    st.text_input.side_effect = lambda label, value, **kw: value
    st.text_area.side_effect = lambda label, value, height: (
        "Correction" if label == "Notes" else value
    )
    st.selectbox.side_effect = lambda label, options, index, **kw: (
        "Review" if label == "Status" else options[index]
    )
    with (
        patch.dict(sys.modules, {"streamlit": st}),
        patch("lead_bank.queues", return_value=queues(path)),
        patch("lead_bank.LEADS", path),
    ):
        runpy.run_path(str(Path(__file__).parents[1] / "app.py"))
    st.rerun.assert_called_once()
    assert (
        st.text_input.call_count == 5
        and st.text_area.call_count == 2
        and st.selectbox.call_count == 2
    )
    if action == "Cancel":
        assert before == path.read_bytes()
    else:
        row = queues(path)["Review"][0]
        assert (
            row["Notes"] == "Correction"
            and row["Feedback / Rejection Reason"] == "Personal note"
        )
        assert row["Suggested CV"] == "Machine Learning"


def test_feedback_persistence(files: tuple[Path, Path, Path]) -> None:
    _, path, _ = files
    import_leads(*files)
    original = queues(path)["Priority"][0]
    assert feedback_text(original) == "Personal note"
    with pytest.raises(ValueError):
        save_feedback(path, original, None, "No rating")
    assert save_feedback(path, original, RATINGS[0], "New explanation")
    with pytest.raises(ValueError, match="changed"):
        save_feedback(path, original, RATINGS[1], "Stale")
    saved = queues(path)["Priority"][0]
    assert saved == original | {
        "Fit rating": RATINGS[0],
        FEEDBACK: "New explanation",
        "Original feedback": "Personal note",
    }
    assert "Personal note" in feedback_text(saved)
    assert edit(path, saved)
    moved = queues(path)["Review"][0]
    assert feedback_text(moved) == feedback_text(saved)
    assert save_feedback(path, moved, RATINGS[2], "")
    skipped = queues(path)["Review"][0]
    assert RATINGS[2] in feedback_text(skipped)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(
            """UPDATE leads SET fields=json_set(fields,'$."Application queue"','Archived') WHERE job_id=1"""
        )
        archived = json.loads(
            db.execute("SELECT fields FROM leads WHERE job_id=1").fetchone()[0]
        )
    assert feedback_text(archived) == feedback_text(skipped)
    assert all(r["Job Scout ID"] != "1" for r in queues(path)["Review"])
    with pytest.raises(ValueError):
        save_feedback(path, archived, RATINGS[0], "changed")


@pytest.mark.parametrize("action", ["Cancel", "Save Feedback"])
def test_feedback_dialog(files: tuple[Path, Path, Path], action: str) -> None:
    source, path, _ = files
    rows = json.loads(source.read_text())
    rows[1][16] = None
    source.write_text(json.dumps(rows))
    import_leads(*files)
    before = path.read_bytes()
    st = MagicMock()
    st.session_state = {"section": "Job Discovery"}
    st.text_input.return_value = ""
    st.dialog.return_value = lambda fn: fn
    st.columns.return_value = MagicMock(), MagicMock()
    st.button.side_effect = lambda label, **kw: kw.get("key") == "edit_feedback_2"
    st.form_submit_button.side_effect = lambda label, **kw: label == action
    st.radio.return_value = RATINGS[1]
    st.text_area.return_value = "Maybe"
    with (
        patch.dict(sys.modules, {"streamlit": st}),
        patch("lead_bank.queues", return_value=queues(path)),
        patch("lead_bank.LEADS", path),
    ):
        runpy.run_path(str(Path(__file__).parents[1] / "app.py"))
    assert any(c.args[0] == "Add Feedback" for c in st.button.call_args_list)
    st.radio.assert_called_once_with("Fit rating", RATINGS, index=None)
    st.rerun.assert_called_once()
    if action == "Cancel":
        assert path.read_bytes() == before
    else:
        assert (
            feedback_text(queues(path)["Priority"][1]) == "2/3 Worth Reviewing  \nMaybe"
        )


@pytest.mark.parametrize("reason", ARCHIVE_REASONS)
@pytest.mark.parametrize("group", ["Priority", "Review"])
def test_archive_preserves_lead(
    files: tuple[Path, Path, Path], group: str, reason: str
) -> None:
    _, path, _ = files
    import_leads(*files)
    original = queues(path)[group][0]
    assert edit(path, original, group)
    row = queues(path)[group][0]
    assert save_feedback(path, row, RATINGS[2], "Keep this")
    before = queues(path)
    selected = before[group][0]
    key = int(selected["Job Scout ID"])
    with closing(sqlite3.connect(path)) as db:
        others = db.execute("SELECT * FROM leads WHERE job_id<>?", (key,)).fetchall()
        archive_lead(path, selected, reason)
        stored = json.loads(
            db.execute("SELECT fields FROM leads WHERE job_id=?", (key,)).fetchone()[0]
        )
        assert stored["Archived UTC"].endswith("+00:00")
        assert stored == selected | {
            "Archived UTC": stored["Archived UTC"],
            "Archive reason": reason,
        }
        assert (
            db.execute("SELECT * FROM leads WHERE job_id<>?", (key,)).fetchall()
            == others
        )
    before[group].pop(0)
    assert queues(path) == before
    snapshot = path.read_bytes()
    with pytest.raises(ValueError, match="changed"):
        archive_lead(path, selected, "Other")
    with pytest.raises(ValueError, match="differs"):
        import_leads(*files)
    assert queues(path) == before and path.read_bytes() == snapshot


def test_archive_guard_and_rollback(files: tuple[Path, Path, Path]) -> None:
    _, path, _ = files
    import_leads(*files)
    row = queues(path)["Priority"][0]
    for reason in (None, "", "Skip"):
        with pytest.raises(ValueError, match="reason"):
            archive_lead(path, row, reason)
    for key in ("8", "999"):
        with pytest.raises(ValueError):
            archive_lead(path, row | {"Job Scout ID": key}, "Applied")
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("""CREATE TRIGGER fail AFTER UPDATE ON leads
        BEGIN SELECT RAISE(FAIL,'simulated failure'); END""")
    before = path.read_bytes()
    with pytest.raises(sqlite3.IntegrityError):
        archive_lead(path, row, "Other")
    assert path.read_bytes() == before
    assert queues(path)["Priority"][0] == row


@pytest.mark.parametrize("action", ["Cancel", "Archive Job"])
def test_archive_dialog(files: tuple[Path, Path, Path], action: str) -> None:
    _, path, _ = files
    import_leads(*files)
    before = path.read_bytes()
    st = MagicMock()
    st.session_state = {"section": "Job Discovery"}
    st.text_input.return_value = ""
    st.dialog.return_value = lambda fn: fn
    st.columns.return_value = MagicMock(), MagicMock()
    st.button.side_effect = lambda label, **kw: kw.get("key") == "archive_lead_1"
    st.form_submit_button.side_effect = lambda label, **kw: label == action
    st.radio.return_value = "Applied"
    with (
        patch.dict(sys.modules, {"streamlit": st}),
        patch("lead_bank.queues", return_value=queues(path)),
        patch("lead_bank.LEADS", path),
    ):
        runpy.run_path(str(Path(__file__).parents[1] / "app.py"))
    st.radio.assert_called_once_with(
        "Archive reason", ("Applied", "Not interested", "Other"), index=None
    )
    st.rerun.assert_called_once()
    if action == "Cancel":
        assert path.read_bytes() == before
    else:
        assert st.session_state["lead_result"] == "Job archived."
        assert len(queues(path)["Priority"]) == 1


@pytest.mark.parametrize("ready", [True, False])
def test_retraining_requires_separate_activation(ready: bool) -> None:
    st = MagicMock()
    st.session_state = {"section": "Job Discovery"}
    st.text_input.return_value = ""
    st.columns.return_value = MagicMock(), MagicMock()
    st.button.side_effect = lambda label, **kw: kw.get("key") == "retrain_network"
    metric = {"n": 40, "balanced_accuracy": 0.4, "macro_f1": 0.4}
    result = {
        "ready": ready,
        "ref": "demo",
        "historical": 40,
        "new": 0,
        "skills": 4,
        "excluded": 1,
        "conflicts": 1,
        "before": metric,
        "after": metric,
    }
    with (
        patch.dict(sys.modules, {"streamlit": st}),
        patch(
            "lead_bank.queues",
            return_value={"Priority": [], "Review": [], "Unclassified": []},
        ),
        patch("lead_bank.run_discovery") as search,
        patch("lead_bank.model_action", return_value=result) as action,
        patch("web_shadow.state", return_value={"previous": None}),
    ):
        runpy.run_path(str(Path(__file__).parents[1] / "app.py"))
        action.assert_called_once_with("train")
        assert (
            "Activate New Model" in [c.args[0] for c in st.button.call_args_list]
        ) == ready
        if ready:
            st.button.side_effect = lambda label, **kw: (
                kw.get("key") == "activate_candidate"
            )
            action.return_value = {"active": "demo", "previous": "initial"}
            runpy.run_path(str(Path(__file__).parents[1] / "app.py"))
            action.assert_called_with("activate", "demo")
        search.assert_not_called()


@pytest.fixture
def banks(tmp_path: Path) -> tuple[Path, Path, Lead]:
    apps, leads = tmp_path / "apps.db", tmp_path / "leads.db"
    selected = lead(-1, "Worth reviewing") | {
        "Original description": "Exact\ntext",
        "Source keys": json.dumps(["stable-posting"]),
        "Neural metadata": "original",
    }
    with closing(sqlite3.connect(apps)) as db:
        db.execute(SCHEMA)
    with closing(sqlite3.connect(leads)) as db, db:
        db.execute(
            "CREATE TABLE leads(job_id INTEGER PRIMARY KEY,fields TEXT,application_ref TEXT)"
        )
        db.executemany(
            "INSERT INTO leads VALUES(?,?,NULL)",
            [(-1, json.dumps(selected)), (2, json.dumps(lead(2, "Apply today")))],
        )
    return apps, leads, selected


@pytest.mark.parametrize(
    "action,submitted,rating",
    [
        ("Cancel", True, RATINGS[1]),
        ("Save", False, RATINGS[1]),
        ("Save", True, None),
        ("Save", True, RATINGS[1]),
    ],
)
def test_apply_dialog(
    banks: tuple[Path, Path, Lead], action: str, submitted: bool, rating: str | None
) -> None:
    apps, leads, selected = banks
    before = (apps.read_bytes(), leads.read_bytes())
    st = MagicMock()
    st.session_state = {"section": "Job Discovery"}
    st.text_input.return_value = ""
    st.dialog.return_value = lambda fn: fn
    st.button.side_effect = lambda label, **kw: kw.get("key") == "apply_lead_-1"
    st.columns.return_value = MagicMock(), MagicMock()
    st.text_input.side_effect = lambda label, value, **kw: (
        "Edited" if label == "Company *" else value
    )
    st.selectbox.side_effect = ["ML", "Applied"]
    st.date_input.return_value = date.today()
    st.checkbox.return_value = submitted
    st.radio.return_value = rating
    st.text_area.return_value = "Added context"
    st.form_submit_button.side_effect = lambda label, **kw: label == action
    with (
        patch.dict(sys.modules, {"streamlit": st}),
        patch("lead_bank.queues", return_value=queues(leads)),
        patch("lead_bank.LEADS", leads),
        patch("application_bank.DATABASE", apps),
    ):
        runpy.run_path(str(Path(__file__).parents[1] / "app.py"))
    assert [
        c.kwargs["value"]
        for c in st.text_input.call_args_list
        if c.args[0] != "Search jobs"
    ] == [selected[k] for k in ("Employer", "Job title", "Location", "Application URL")]
    assert st.selectbox.call_args_list[0].kwargs["index"] == 1
    st.warning.assert_called_once()
    assert st.radio.call_args.kwargs["index"] is None
    if action == "Cancel" or not submitted or not rating:
        assert (apps.read_bytes(), leads.read_bytes()) == before
        if action == "Save":
            st.error.assert_called_once()
        return
    with closing(sqlite3.connect(leads)) as db:
        raw, ref = db.execute(
            "SELECT fields,application_ref FROM leads WHERE job_id=-1"
        ).fetchone()
        assert db.execute(
            "SELECT fields,application_ref FROM leads WHERE job_id=2"
        ).fetchone() == (json.dumps(lead(2, "Apply today")), None)
    saved = json.loads(raw)
    assert saved["Archive reason"] == "Applied" and saved["Archived UTC"]
    assert (
        saved["Fit rating"] == rating
        and saved[FEEDBACK] == "Personal note\nAdded context"
    )
    assert all(
        saved[k] == v
        for k, v in selected.items()
        if k not in (FEEDBACK, "Archive reason", "Archived UTC")
    )
    assert not queues(leads)["Review"]
    assert visible_applications(apps) == {
        json.loads(ref)["identity"]: (
            "Edited",
            "Scientist",
            "Chicago / IL",
            selected["Application URL"],
            date.today().isoformat(),
            "CV-ML-01",
            "Applied",
        )
    }
    with pytest.raises(ValueError, match="already linked"):
        record(banks)
    assert len(visible_applications(apps)) == 1


def record(banks: tuple[Path, Path, Lead], company: str = "Example") -> str:
    return apply_lead(
        *banks,
        company,
        "Scientist",
        "",
        "",
        date.today(),
        None,
        "Applied",
        submitted=True,
        rating=RATINGS[0],
        explanation="new",
        confirmed=True,
    )


def test_apply_existing_feedback_and_identity(banks: tuple[Path, Path, Lead]) -> None:
    apps, leads, original = banks
    save_feedback(leads, original, RATINGS[2], "existing")
    with pytest.raises(ValueError, match="changed"):
        record(banks)
    updated = queues(leads)["Review"][0]
    record((apps, leads, updated))
    with closing(sqlite3.connect(leads)) as db, db:
        saved = json.loads(
            db.execute("SELECT fields FROM leads WHERE job_id=-1").fetchone()[0]
        )
        for k in ("Fit rating", FEEDBACK, "Original feedback"):
            assert saved[k] == updated[k]
        other = lead(2, "Apply today") | {
            "Source keys": original["Source keys"],
            "Application URL": "",
        }
        db.execute("UPDATE leads SET fields=? WHERE job_id=2", (json.dumps(other),))
    with pytest.raises(ValueError, match="already associated"):
        record((apps, leads, other), "Different")
    assert len(visible_applications(apps)) == 1


def test_apply_equivalent_url(banks: tuple[Path, Path, Lead]) -> None:
    apps, leads, _ = banks
    save_application(
        apps,
        "Other",
        "Title",
        "",
        "https://EXAMPLE.org/jobs/1/?utm_source=x",
        date.today(),
        None,
        "Interview",
    )
    with pytest.raises(ValueError, match="already associated"):
        record(banks)
    assert len(visible_applications(apps)) == 1 and queues(leads)["Review"]


def test_apply_rollback(banks: tuple[Path, Path, Lead]) -> None:
    apps, leads, _ = banks
    with pytest.raises(ValueError, match="required"):
        record(banks, " ")
    with closing(sqlite3.connect(leads)) as db:
        db.execute(
            "CREATE TRIGGER fail AFTER UPDATE ON leads BEGIN SELECT RAISE(ABORT,'link failed'); END"
        )
    before = leads.read_bytes()
    with pytest.raises(sqlite3.IntegrityError, match="link failed"):
        record(banks)
    assert not visible_applications(apps) and leads.read_bytes() == before


def test_conservative_role_identity():
    from job_scout.posting_identity import role

    base = role("Acme, LLC", "Quantitative Researcher")
    assert base and role(" ACME Inc. ", "quantitative  - researcher") == base
    assert not role("", "Scientist") and not role("Acme", "")
    titles = [
        "Quantitative Researcher",
        "Senior Quantitative Researcher",
        "Quantitative Researcher 2027",
        "Quantitative Researcher 2028",
        "Quantitative Researcher - PhD",
        "Quantitative Researcher - Master's",
        "Quantitative Researcher - ML",
        "Quantitative Researcher - Intern",
        "C Engineer",
        "C++ Engineer",
        "C# Engineer",
    ]
    assert len({role("Acme", t) for t in titles}) == len(titles)


def test_incomplete_names_and_archives_are_independent(tmp_path):
    path = tmp_path / "leads.db"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(
            "CREATE TABLE leads(job_id INTEGER PRIMARY KEY,fields,application_ref)"
        )
        for i in range(4):
            row = lead(i, "Archived" if i == 0 else "High priority") | {
                "Application URL": f"https://example.org/{i}",
                "Employer": "" if i > 1 else "Acme",
            }
            db.execute("INSERT INTO leads VALUES(?,?,NULL)", (i, json.dumps(row)))
    assert [r["Job Scout ID"] for r in queues(path)["Priority"]] == ["1", "2", "3"]


def test_search_active_leads() -> None:
    first = lead(-2, "High priority")
    second = lead(3, "High priority") | {"Employer": "Other"}
    third = lead(-1, "Worth reviewing") | {
        "Job title": "Engineer",
        "Location": "Boston",
    }
    groups = {
        "Priority": [first, second],
        "Review": [third, {}],
        "Unclassified": [lead(7, "Unknown")],
    }
    for query in ["", "  \t "]:
        assert search_leads(groups, query) == groups
    for query, priority, review in [
        ("  EXamP ", [first], [third]),
        ("cient", [first, second], []),
        ("bost", [], [third]),
        ("CHIC   oth sci", [second], []),
        ("example chicago sci", [first], []),
        ("chicago engineer", [], []),
        ("personal note", [], []),
    ]:
        assert search_leads(groups, query) == {"Priority": priority, "Review": review}
    assert search_leads(groups, "")["Review"] == [third, {}]
    assert search_leads(groups, "")["Priority"] == [first, second]


@pytest.mark.parametrize(
    "field",
    ["Original description", "Qualification check", "Skills", "Notes", FEEDBACK],
)
def test_search_excludes_metadata(field: str) -> None:
    hidden = lead(-1, "High priority") | {field: "Quantitative analysis"}
    visible = lead(2, "Worth reviewing") | {"Job title": "Quantitative Analyst"}
    with patch("sqlite3.connect", side_effect=AssertionError):
        assert search_leads(
            {"Priority": [hidden], "Review": [visible]}, "quantitative"
        ) == {"Priority": [], "Review": [visible]}


@pytest.mark.parametrize(
    "query,counts", [("Boston", (0, 1)), ("nowhere", (0, 0)), ("", (1, 1))]
)
def test_discovery_search_rendering(query, counts, tmp_path):
    st = MagicMock()
    st.session_state = {"section": "Job Discovery"}
    st.button.return_value = False
    st.columns.return_value = MagicMock(), MagicMock()
    st.text_input.return_value = query
    groups = {
        "Priority": [lead(-1, "High priority")],
        "Review": [lead(-2, "Worth reviewing") | {"Location": "Boston"}],
        "Unclassified": [],
    }
    with (
        patch.dict(sys.modules, {"streamlit": st}),
        patch("lead_bank.LEADS", tmp_path / "web/leads.sqlite3"),
        patch("lead_bank.queues", return_value=groups),
        patch("lead_bank.run_discovery", side_effect=AssertionError),
        patch("lead_bank.model_action", side_effect=AssertionError),
        patch("gmail_auth.connected", return_value=False),
        patch("sqlite3.connect", side_effect=AssertionError),
    ):
        runpy.run_path(str(Path(__file__).parents[1] / "app.py"))
    st.text_input.assert_called_once()
    assert (
        st.text_input.call_args.kwargs["placeholder"]
        == "Search by job title, company or location..."
    )
    assert st.expander.call_count == sum(counts)
    for bucket, n in zip(("Priority", "Review"), counts, strict=True):
        assert any(
            c.args[0].endswith(f"{bucket} ({n})") for c in st.subheader.call_args_list
        )
    assert any(c.args == ("No matching jobs.",) for c in st.write.call_args_list) == (
        not sum(counts)
    )
