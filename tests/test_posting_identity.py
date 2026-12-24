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
