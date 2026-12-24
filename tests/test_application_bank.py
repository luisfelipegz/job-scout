import json
from pathlib import Path

import pytest

from application_bank import COLUMNS, display, history, import_snapshot
from job_scout.sheets.workbook import HEADERS, literal


def fixture(path: Path, rows: list[list[str | int]]) -> None:
    header: list[str | int] = list(HEADERS)
    apps = {
        "properties": {
            "title": "Applications",
            "sheetId": 1,
            "gridProperties": {"rowCount": 4 + len(rows)},
        },
        "data": [
            {
                "startRow": 3,
                "rowData": [
                    {"values": [literal(x) for x in row]} for row in [header, *rows]
                ],
            }
        ],
    }
    dashboard = {
        "properties": {
            "title": "Dashboard",
            "sheetId": 2,
            "gridProperties": {"rowCount": 4},
        },
        "data": [
            {
                "startRow": 3,
                "startColumn": 1,
                "rowData": [
                    {"values": [{"effectiveValue": {"numberValue": len(rows)}}]}
                ],
            }
        ],
    }
    path.write_text(json.dumps({"sheets": [apps, dashboard]}))


def test_snapshot(tmp_path: Path) -> None:
    source = tmp_path / "tracker.json"
    db = tmp_path / "bank.sqlite3"
    first: list[str | int] = [
        46000,
        "Example",
        "Research",
        "",
        "Boston",
        "",
        "",
        "https://example.org/a\nhttps://example.org/b",
        "",
        "CV-X",
        "",
        "Applied",
    ]
    second: list[str | int] = [46001, "Example", "Research"]
    fixture(source, [first, second])
    assert import_snapshot(source, db) == 2
    before = db.read_bytes()
    fixture(source, [second, first])
    assert import_snapshot(source, db) == 0
    latest, earlier = history(db)
    assert latest[4] > earlier[4]
    assert latest[5:] == ("", "")
    assert earlier[5:] == ("CV-X", "Applied")
    assert list(display(earlier)) == list(COLUMNS)
    assert display(earlier)["Job URL"].count("https://") == 2
    assert db.read_bytes() == before
    fixture(source, [first, first])
    with pytest.raises(ValueError, match="Duplicate"):
        import_snapshot(source, db)
    first[11] = ""
    fixture(source, [first, second])
    with pytest.raises(ValueError, match="changed"):
        import_snapshot(source, db)
    assert history(db) == [latest, earlier]


def test_no_url_or_location(tmp_path: Path) -> None:
    row = display(("Example", "Research", "N/A", "referral", "2026-01-01", "", ""))
    assert row["Job URL"] == row["Location"] == ""
    import sqlite3

    with pytest.raises(sqlite3.OperationalError):
        history(tmp_path / "absent.sqlite3")
    assert not (tmp_path / "absent.sqlite3").exists()


@pytest.mark.parametrize(
    ("identifier", "label"),
    [
        ("CV-QUANT-01", "Quant"),
        ("CV-ML-01", "ML"),
        ("CV-RESEARCH-01", "Research"),
        ("CV-DS-01", "Data Science"),
        ("CV-GENERAL-01", "General"),
        ("CV-X", "CV-X"),
        ("", ""),
    ],
)
def test_cv_display(identifier: str, label: str) -> None:
    assert (
        display(("Example", "Engineer", "", "", "2026-01-02", identifier, ""))[
            "CV Used"
        ]
        == label
    )


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("New York City / NY", "New York, NY, USA"),
        ("Austin / TX", "Austin, TX, USA"),
        ("Boston / MA", "Boston, MA, USA"),
        ("Chicago / IL", "Chicago, IL, USA"),
        ("San Francisco / CA", "San Francisco, CA, USA"),
        ("Menlo Park, CA", "Menlo Park, CA, USA"),
        ("USA", "Unspecified city, USA"),
        ("CA", "Unspecified city, CA, USA"),
        ("London / UK", "London, UK"),
        ("UK", "Unspecified city, UK"),
        ("Toronto / Canada", "Toronto, Canada"),
        ("Paris", "Paris"),
        ("Unknown", "Unknown"),
        ("Remote / TBD", "Remote / TBD"),
        ("", ""),
        ("N/A", ""),
        ("Chicago / IL\nMiami / FL", "Chicago, IL, USA  \nMiami, FL, USA"),
    ],
)
def test_location_display(source: str, expected: str) -> None:
    assert (
        display(("Example", "Engineer", source, "", "2026-01-02", "", ""))["Location"]
        == expected
    )


def test_display_preserves_database(tmp_path: Path) -> None:
    source = tmp_path / "tracker.json"
    db = tmp_path / "applications.sqlite3"
    fixture(
        source,
        [
            [
                46000,
                "Example",
                "Research",
                "",
                "Boston / MA",
                "",
                "",
                "https://example.org/job",
                "",
                "CV-ML-01",
                "",
                "Applied",
            ]
        ],
    )
    import_snapshot(source, db)
    before = db.read_bytes()
    shown = display(history(db)[0])
    assert list(shown) == list(COLUMNS)
    assert shown["Job URL"] == "[Open](https://example.org/job)"
    assert shown["CV Used"] == "ML" and shown["Location"] == "Boston, MA, USA"
    original = history(db)[0]
    assert (original[2], original[5]) == ("Boston / MA", "CV-ML-01")
    assert before == db.read_bytes()


@pytest.mark.parametrize(
    ("stage", "status"),
    [
        ("Applied", ":green-badge[✓ Active]"),
        ("Online Assessment", ":green-badge[✓ Active]"),
        ("Interview", ":green-badge[✓ Active]"),
        ("Offer", ":blue-badge[★ Offer]"),
        ("Rejected", ":red-badge[✕ Rejected]"),
        ("Withdrawn", ":gray-badge[Withdrawn]"),
        ("On Hold", ":gray-badge[On Hold]"),
        ("", ""),
    ],
)
def test_application_entry(stage: str, status: str) -> None:
    from application_bank import entry

    summary, details = entry(
        (
            "Example",
            "Scientist",
            "Boston / MA",
            "https://example.org/job",
            "2026-12-01",
            "CV-ML-01",
            stage,
        )
    )
    assert summary == "**Scientist**\n*Example*" + (f" {status}" if status else "")
    assert details.splitlines() == [
        "**Position:** Scientist  ",
        "**Company:** Example  ",
        "**Location:** Boston, MA, USA  ",
        "**Job URL:** [Open](https://example.org/job)  ",
        "**Date Applied:** 2026-12-01  ",
        "**CV Used:** ML  ",
        f"**Stage:** {stage}",
    ]


def test_application_groups(tmp_path: Path) -> None:
    from collections import Counter

    from application_bank import group_applications

    stages = [
        "Applied",
        "Rejected",
        "Offer",
        "Interview",
        "Withdrawn",
        "Rejected",
        "On Hold",
        "Online Assessment",
        "",
    ]
    source = tmp_path / "tracker.json"
    db = tmp_path / "bank.sqlite3"
    fixture(
        source,
        [
            [46000 + i, "Example", f"Role {i}", "", "", "", "", "", "", "", "", stage]
            for i, stage in enumerate(stages)
        ],
    )
    import_snapshot(source, db)
    records = history(db)
    active, rejected, other = group_applications(records)
    assert (len(active), len(rejected), len(other)) == (3, 2, 4)
    assert [r[-1] for r in active] == ["Online Assessment", "Interview", "Applied"]
    assert [r[-1] for r in rejected] == ["Rejected", "Rejected"]
    assert [r[-1] for r in other] == ["", "On Hold", "Withdrawn", "Offer"]
    assert Counter(active + rejected + other) == Counter(records)
    for group in (active, rejected, other):
        assert group == sorted(group, key=lambda r: r[4], reverse=True)
