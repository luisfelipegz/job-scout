"""Local matching keys shared by discovery and historical reconciliation."""

import re
from urllib.parse import parse_qsl, urlencode, urlsplit


def canonical(url: str) -> str:
    """Remove tracking parameters but retain identifiers in query strings."""
    parts = urlsplit(url)
    params = sorted(
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if not k.lower().startswith("utm_")
        and k.lower() not in {"gh_src", "ref", "source"}
    )
    return (
        parts.netloc.lower()
        + parts.path.rstrip("/")
        + "?"
        + urlencode(params)
        + ("#" + parts.fragment if parts.fragment else "")
    )


def urlkey(url: str) -> str:
    return canonical(url) if url.startswith(("http://", "https://")) else ""


def urls(cell: str) -> set[str]:
    """Extract all posting links, including aggregator and direct ATS URLs."""
    return {urlkey(x) for x in re.findall(r"https?://[^\s<>\"]+", cell)}


def name(company: str, title: str) -> tuple[str, str]:
    def words(value: str) -> str:
        return " ".join(re.findall(r"[\w+#]+", value.casefold().replace("&", " and ")))

    return words(company), words(title)


def role(company: str, title: str) -> tuple[str, str] | None:
    """Conservative Web recommendation key. Never compare incomplete pairs."""
    # Match before name() strips punctuation so bare US and specializations survive.
    title = re.sub(
        r"\(\s*(?:USA?|United\s+States|U\s*\.\s*S\s*\.(?:\s*A\s*\.)?)\s*\)\s*\Z",
        "",
        title,
        flags=re.IGNORECASE,
    )
    employer, position = name(company, title)
    employer = re.sub(
        r" (?:incorporated|inc|corporation|corp|llc|l l c|ltd|limited|llp|l l p|gmbh)$",
        "",
        employer,
    )
    if not employer or not position:
        return None
    return employer, position
