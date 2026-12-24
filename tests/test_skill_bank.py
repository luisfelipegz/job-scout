"""Local Skills page checks using synthetic Legacy rows and mocked Streamlit."""

import hashlib
import json
import runpy
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from skill_bank import (
    LEVELS,
    OVERRIDES,
    add_skill,
    display_name,
    load_skills,
    project_evidence,
    remove_skill,
    save_levels,
    search_skills,
)


@pytest.fixture
def inventory(tmp_path: Path) -> Path:
    path = tmp_path / "inventory.sqlite3"
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript("""
        CREATE TABLE skill_inventory(id TEXT PRIMARY KEY,name,family,current_level,confirmed,theory,theory_confirmed,evidence,notes);
        CREATE TABLE skill_history(skill,source);
        INSERT INTO skill_inventory VALUES
        ('a','Model A','Methods','none',1,'advanced',1,'{}',''),
        ('b','Model B','Methods',NULL,0,'basic',0,'{}',''),
        ('c','Model A','Tools','working',1,'unknown',1,'{}',''),
        ('d','Old','Tools','advanced',1,'basic',1,'{}',''),
        ('e','Composite','Tools','advanced',1,'basic',1,'{}','');
        INSERT INTO skill_history VALUES ('d','superseded: new'),('e','archive: composite'),('a','manual');
        """)
        db.execute(
            "UPDATE skill_inventory SET evidence=?,notes=? WHERE id='a'",
            (
                json.dumps(
                    {
                        "profile.toml": {
                            "status": "explicit",
                            "excerpt": "First source",
                        },
                        "cv.txt": {"status": "partial", "excerpt": "Second source"},
                    }
                ),
                "User note",
            ),
        )
    return path


def test_inventory(inventory: Path) -> None:
    before = inventory.read_bytes()
    rows = load_skills(inventory)
    assert [s.identity for s in rows] == ["a", "b", "c"]
    assert [s.identity for s in search_skills(rows, "")] == ["a", "c", "b"]
    assert [s.identity for s in search_skills(rows, "dEl A")] == ["a", "c"]
    assert not search_skills(rows, "Methods")
    assert len(rows[0].evidence) == 3
    assert rows[0].practical == "None" and rows[0].theoretical == "Advanced"
    assert (
        rows[1].practical == "Unknown" and rows[1].theoretical == "Basic (unconfirmed)"
    )
    assert not rows[1].evidence
    assert inventory.read_bytes() == before


def test_project_scope(tmp_path: Path) -> None:
    data = {
        "version": "support-1",
        "reviews": [
            [
                {"record_id": "E1", "skill": "a", "outcome": "rejected"},
                {
                    "record_id": "E2",
                    "skill": "a",
                    "outcome": "restricted",
                    "contribution": "Assisted",
                    "limitation": "No leadership",
                },
            ]
        ],
        "results": [
            {
                "reference": {
                    "link": {"skill": "a", "record_id": rid, "quote": "Test quote"}
                },
                "kind": "tool",
                "status": "supported",
            }
            for rid in ["E1", "E3"]
        ],
    }
    encoded = json.dumps(data, sort_keys=True)
    digest = hashlib.sha256((encoded + "report").encode()).hexdigest()
    folder = tmp_path / "support-1" / digest[:16]
    folder.mkdir(parents=True)
    (folder / "results.json").write_text(encoded)
    (folder / "review.md").write_text("report")
    result = project_evidence(tmp_path)["a"]
    assert (
        len(result) == 2 and "restricted" in result[0] and "No leadership" in result[0]
    )
    assert "automatically linked" in result[1] and "E3" in result[1]
    (folder / "review.md").write_text("changed")
    with pytest.raises(ValueError):
        project_evidence(tmp_path)


def render(
    inventory: Path,
    query: str = "",
    click: str = "",
    action: str = "",
    pending: str = "",
) -> MagicMock:
    st = MagicMock()
    st.columns.return_value = [MagicMock() for _ in range(4)]
    st.session_state = {"section": "Skills"}
    if pending:
        st.session_state["remove_skill_id"] = pending
    st.text_input.return_value = query
    st.dialog.return_value = lambda fn: fn
    st.button.side_effect = lambda label, **kw: kw.get("key") == click
    if click == "add_skill":
        st.selectbox.side_effect = lambda label, options, index, **kw: options[index]
    else:
        st.selectbox.side_effect = ["expert", "basic"]
    st.form_submit_button.side_effect = lambda label, **kw: label == action
    with (
        patch.dict(sys.modules, {"streamlit": st}),
        patch("skill_bank.load_skills", return_value=load_skills(inventory)),
        patch(
            "skill_bank.add_skill",
            side_effect=lambda *args: add_skill(*args, path=inventory),
        ),
        patch(
            "skill_bank.remove_skill",
            side_effect=lambda skill: remove_skill(skill, path=inventory),
        ),
        patch(
            "skill_bank.save_levels",
            side_effect=lambda *args: save_levels(*args, path=inventory),
        ),
    ):
        runpy.run_path(str(Path(__file__).parents[1] / "app.py"))
    return st


def skill_cards(st: MagicMock) -> list[MagicMock]:
    return [
        call
        for call in st.button.call_args_list
        if call.kwargs.get("key", "").startswith("skill_banner_")
    ]


@pytest.mark.parametrize("query", ["DEL b", ""])
def test_page(inventory: Path, query: str) -> None:
    st = render(inventory, query)
    st.write.assert_any_call("Total skills: 3")
    st.expander.assert_not_called()
    st.subheader.assert_not_called()
    cards = skill_cards(st)
    assert [c.kwargs["key"] for c in cards] == (
        ["skill_banner_b"]
        if query
        else ["skill_banner_a", "skill_banner_c", "skill_banner_b"]
    )
    assert "P: Unknown · T: Basic (unconfirmed)" in cards[-1].args[0]
    if not query:
        assert cards[0].args[0] == "**Model A** *P: None · T: Advanced*"
    assert all(c.kwargs["icon_position"] == "right" for c in cards)
    for hidden in (
        "evidence",
        "first source",
        "second source",
        "user note",
        "methods",
        "tools",
    ):
        assert hidden not in str(st.mock_calls).lower()


@pytest.mark.parametrize("action", ["Cancel", "Save Changes"])
def test_dialog(inventory: Path, action: str) -> None:
    before = inventory.read_bytes()
    original = load_skills(inventory)
    st = render(inventory, click="skill_banner_c", action=action)
    st.form.assert_called_once_with("skill_c", border=False, enter_to_submit=False)
    st.markdown.assert_called_once_with("**Model A**")
    assert [c.args[1][c.kwargs["index"]] for c in st.selectbox.call_args_list] == [
        "working",
        "unknown",
    ]
    st.rerun.assert_called_once()
    saved = load_skills(inventory)
    assert original[:2] == saved[:2]
    if action == "Cancel":
        assert not (inventory.parent / OVERRIDES).exists()
        assert original == saved
    else:
        assert (saved[2].practical, saved[2].theoretical) == ("Expert", "Basic")
        assert "P: Expert · T: Basic" in skill_cards(render(inventory))[1].args[0]
    assert before == inventory.read_bytes()


def test_partial_edit(inventory: Path) -> None:
    from job_scout.skills.inventory import LEVELS as legacy

    assert LEVELS == legacy
    skill = load_skills(inventory)[0]
    save_levels(skill, "working", "advanced", path=inventory)
    with closing(sqlite3.connect(inventory.parent / OVERRIDES)) as db:
        assert db.execute("SELECT * FROM overrides").fetchall() == [
            ("a", "working", None)
        ]
    updated = load_skills(inventory)[0]
    save_levels(updated, "working", "none", path=inventory)
    result = load_skills(inventory)[0]
    assert (result.practical, result.theoretical) == ("Working", "None")
    assert result.evidence == skill.evidence and result.category == skill.category
    with pytest.raises(ValueError):
        save_levels(result, "bogus", "none", path=inventory)


@pytest.mark.parametrize(
    "label",
    [
        "A/B Testing",
        "AWS",
        "ASIC",
        "C++",
        "Python",
        "PyTorch",
        "TensorFlow",
        "NumPy",
        "pandas",
        "scikit-learn",
        "GitHub",
        "Git",
        "SQL",
        "CUDA",
        "GARCH",
        "LLM",
        "LLMs",
        "NLP",
        "Geant4",
        "LaTeX",
        "XGBoost",
        "LightGBM",
        "GaN Semiconductors",
        "GPU Computing",
        "Generative AI",
        "Power BI",
        "OpenMP",
        "LabVIEW",
        "gRPC",
        "Device Testing",
        "Quantitative Research",
    ],
)
def test_display_spelling(label: str) -> None:
    assert display_name(label.lower()) == label
    assert display_name(label) == label


def test_grid_and_normalized_edit(inventory: Path) -> None:
    with closing(sqlite3.connect(inventory)) as db, db:
        db.executemany(
            "INSERT INTO skill_inventory VALUES(?,?,'Tools','working',1,'basic',1,'{}','')",
            [
                ("stable-hpc", "high performance computing"),
                ("framework", "pytorch"),
                ("language", "c++"),
            ],
        )
    before = inventory.read_bytes()
    st = render(inventory, click="skill_banner_framework", action="Save Changes")
    assert [c.args[0] for c in st.columns.call_args_list] == [4, 4]
    assert [c.kwargs["key"] for c in skill_cards(st)] == [
        "skill_banner_" + k
        for k in ("language", "stable-hpc", "a", "c", "b", "framework")
    ]
    st.markdown.assert_called_once_with("**PyTorch**")
    assert inventory.read_bytes() == before
    rows = {s.identity: s for s in load_skills(inventory)}
    assert rows["framework"].name == "pytorch"
    assert rows["framework"].practical_value == "expert"
    assert rows["language"].practical_value == "working"
    for term in ["HIGH PERFORMANCE", "high-Performance"]:
        filtered = render(inventory, term)
        filtered.columns.assert_called_once_with(4, gap="xsmall")
        assert [c.kwargs["key"] for c in skill_cards(filtered)] == [
            "skill_banner_stable-hpc"
        ]


def test_add_dialog_and_reload(inventory: Path) -> None:
    before = inventory.read_bytes()
    render(inventory, "pytorch", "add_skill", "Cancel")
    assert not (inventory.parent / OVERRIDES).exists()
    st = render(inventory, "pytorch", "add_skill", "Add Skill")
    assert [c.args[1][c.kwargs["index"]] for c in st.selectbox.call_args_list] == [
        "none",
        "none",
    ]
    rows = load_skills(inventory)
    new = search_skills(rows, "torch")[0]
    assert new.label == "PyTorch" and new.identity.startswith("web:")
    assert new.practical_value == new.theoretical_value == "none"
    assert len(rows) == len({s.identity for s in rows}) == 4
    render(inventory).write.assert_any_call("Total skills: 4")
    save_levels(new, "advanced", "expert", path=inventory)
    edited = search_skills(load_skills(inventory), "torch")[0]
    assert (edited.identity, edited.practical, edited.theoretical) == (
        new.identity,
        "Advanced",
        "Expert",
    )
    remove_skill(edited, path=inventory)
    assert not search_skills(load_skills(inventory), "torch")
    with closing(sqlite3.connect(inventory.parent / OVERRIDES)) as db:
        assert db.execute(
            "select name,removed,practical,theoretical from skill_state join overrides using(id) where id=?",
            (new.identity,),
        ).fetchone() == ("pytorch", 1, "advanced", "expert")
        assert db.execute("pragma integrity_check").fetchone() == ("ok",)
    with pytest.raises(ValueError, match="already exists"):
        add_skill("PyTorch", "none", "none", path=inventory)
    assert inventory.read_bytes() == before


def test_duplicate_and_order(inventory: Path) -> None:
    for name in ["   ", "model  A", "MODEL B", "a"]:
        with pytest.raises(ValueError):
            add_skill(name, "basic", "working", path=inventory)
        assert len(load_skills(inventory)) == 3
    with pytest.raises(ValueError):
        add_skill("Example", "", "none", path=inventory)
    key = add_skill("high performance computing", "basic", "working", path=inventory)
    assert search_skills(load_skills(inventory), "")[0].identity == key
    with pytest.raises(ValueError, match="already exists"):
        add_skill("High-Performance Computing", "none", "none", path=inventory)


def test_remove_confirmation(inventory: Path) -> None:
    before = inventory.read_bytes()
    original = load_skills(inventory)[0]
    save_levels(original, "working", "advanced", path=inventory)
    private = inventory.parent / OVERRIDES
    snapshot = private.read_bytes()
    st = render(inventory, click="skill_banner_a", action="Remove Skill")
    assert st.session_state["remove_skill_id"] == "a"
    cancel = render(inventory, click="cancel_remove_skill", pending="a")
    cancel.markdown.assert_called_once_with("**Model A**")
    assert private.read_bytes() == snapshot
    render(inventory, click="confirm_remove_skill", pending="a")
    render(inventory).write.assert_any_call("Total skills: 2")
    assert [s.identity for s in search_skills(load_skills(inventory), "model a")] == [
        "c"
    ]
    with closing(sqlite3.connect(private)) as db:
        assert db.execute(
            "select practical from overrides where id='a'"
        ).fetchone() == ("working",)
        assert db.execute(
            "select removed from skill_state where id='a'"
        ).fetchone() == (1,)
    assert original.evidence and inventory.read_bytes() == before
