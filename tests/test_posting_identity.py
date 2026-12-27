"""Posting identity compatibility and worker import isolation."""

import subprocess
import sys
from pathlib import Path

from job_scout.posting_identity import name, urlkey, urls
from job_scout.sheets import plan, reconcile


def test_posting_urls() -> None:
    first = "https://EXAMPLE.org/Role/?utm_source=test&job=2&gh_src=a&b=#apply"
    second = "http://example.org/Role?b=&job=2&ref=email&source=feed#apply"
    different = second.replace("job=2", "job=3")
    assert urlkey(first) == urlkey(second) == "example.org/Role?b=&job=2#apply"
    assert urlkey(different) != urlkey(first)
    cell = f'<{first}>\n"{second}" {different}'
    assert urls(cell) == plan.urls(cell) == {urlkey(first), urlkey(different)}
    for value in ("", "ftp://other", "HTTPS://host", first, second, different):
        assert urlkey(value) == plan.urlkey(value)
        assert urls(value) == plan.urls(value)


def test_historical_names() -> None:
    original = ("Straße & Co.", " R&D — C++/C# ")
    assert name(*original) == reconcile.name("STRASSE and CO", "R and D C++ C#")
    assert name(*original) == ("strasse and co", "r and d c++ c#")
    assert name("", "C++") != name("", "C")


def test_discovery_import_without_sheets() -> None:
    # A fresh interpreter avoids modules cached by other tests.
    subprocess.run(
        [
            sys.executable,
            "-B",
            "-c",
            """
import sys
sys.path.insert(0, 'src')
import web_discovery
assert not any(m == 'job_scout.sheets' or m.startswith('job_scout.sheets.') for m in sys.modules)
""",
        ],
        cwd=Path(__file__).resolve().parents[1],
        check=True,
    )


def test_terminal_us_qualifiers_only_affect_role_keys() -> None:
    from job_scout.posting_identity import role

    base = "Quantitative Researcher - PhD"
    for suffix in (
        "(USA)",
        "(US)",
        "(United States)",
        "(U.S.)",
        "(U.S.A.)",
        " ( uSa )  ",
        "(united   STATES)",
        "( u. S. a. )",
    ):
        title = base + " " + suffix
        assert role("Example", title) == role("Example", base)
        assert name("Example", title) != name("Example", base)
    assert role("Example", "(USA)") is None
    for different in (
        "Senior " + base,
        "Quantitative Researcher - Master's (USA)",
        base + " (2027)",
        base + " (Early Career)",
        base + " (ML)",
        base + " (US Equities)",
        base + " (US Markets)",
        base + " (Remote)",
        base + " (Canada)",
        base + " USA",
        base + " (US) Trading",
        "Quantitative (USA) Researcher - PhD",
    ):
        assert role("Example", different) != role("Example", base)


def test_country_suffix_queue_and_application_match(tmp_path: Path) -> None:
    import json
    import sqlite3
    from contextlib import closing

    from application_bank import SCHEMA
    from lead_bank import HEADERS, lead_overview, queues

    apps = tmp_path / "applications.sqlite3"
    leads = tmp_path / "leads.sqlite3"
    employer = "Trexquant Investment LP"
    title = "Quantitative Researcher - PhD"
    with closing(sqlite3.connect(apps)) as db, db:
        db.execute(SCHEMA)
    with closing(sqlite3.connect(leads)) as db, db:
        db.execute(
            "CREATE TABLE leads(job_id INTEGER PRIMARY KEY,fields,application_ref)"
        )
        for key, suffix, source in (
            (1, " (USA)", "Email"),
            (2, "", "Website"),
            (3, " (US Markets)", "Website"),
        ):
            row = dict.fromkeys(HEADERS, "") | {
                "Job Scout ID": str(key),
                "Employer": employer,
                "Job title": title + suffix,
                "Lead status": "New",
                "Application queue": "Worth reviewing",
                "Discovery sources": source,
                "Application URL": f"https://example.org/{key}",
            }
            db.execute("INSERT INTO leads VALUES(?,?,NULL)", (key, json.dumps(row)))
    before = leads.read_bytes()
    assert [r["Job title"] for r in queues(leads)["Review"]] == [
        title + " (USA)",
        title + " (US Markets)",
    ]
    with closing(sqlite3.connect(apps)) as db, db:
        db.execute(
            "INSERT INTO applications VALUES(?,?,?,?,?,?,?,?)",
            (
                "submitted",
                employer,
                title,
                "New York",
                "https://example.org/another",
                "2025-01-01",
                "",
                "Applied",
            ),
        )
    assert [r["Job title"] for r in queues(leads)["Review"]] == [
        title + " (US Markets)"
    ]
    assert sum(g == "Review" for g, *_ in lead_overview(leads)) == 1
    assert before == leads.read_bytes()
