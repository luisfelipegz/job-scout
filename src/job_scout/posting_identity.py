"""Local matching keys shared by discovery and historical reconciliation."""

import re

from job_scout import storage


def urlkey(url: str) -> str:
    return storage.canonical(url) if url.startswith(("http://", "https://")) else ""


def urls(cell: str) -> set[str]:
    """Extract all posting links, including aggregator and direct ATS URLs."""
    return {urlkey(x) for x in re.findall(r"https?://[^\s<>\"]+", cell)}


def name(company: str, title: str) -> tuple[str, str]:
    def words(value: str) -> str:
        return " ".join(re.findall(r"[\w+#]+", value.casefold().replace("&", " and ")))

    return words(company), words(title)
