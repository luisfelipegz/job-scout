"""Local matching keys shared by discovery and historical reconciliation."""

import re
from urllib.parse import parse_qs, parse_qsl, urlencode, urlsplit


def glassdoor_listing(url: str) -> str:
    """Validate a direct listing locally. Do not resolve tracking redirects."""
    if len(url) > 4096 or re.search(r"[\s\\\x00-\x1f]", url):
        return ""
    try:
        parts = urlsplit(url)
        params = parse_qs(parts.query, keep_blank_values=True, max_num_fields=60)
    except ValueError:
        return ""
    if parts.scheme != "https" or parts.netloc not in {
        "www.glassdoor.com",
        "glassdoor.com",
    }:
        return ""
    partner = parts.path == "/partner/jobListing.htm"
    if not partner and not re.fullmatch(
        r"/(?:job-listing|jobs)/[\w.-]+/?", parts.path, re.IGNORECASE
    ):
        return ""
    if parts.path.rstrip("/").split("/")[-1].casefold() in {
        ".",
        "..",
        "search",
        "category",
        "profile",
        "account",
        "unsubscribe",
        "preferences",
        "index.htm",
    }:
        return ""
    if any(
        k.casefold() in {"jl", "joblistingid"} and k not in {"jobListingId", "jl"}
        for k in params
    ):
        return ""
    direct = params.get("jobListingId", [])
    legacy = params.get("jl", [])
    if direct and (
        not partner or len(direct) != 1 or not re.fullmatch("[0-9]{13}", direct[0])
    ):
        return ""
    if legacy and (len(legacy) != 1 or not re.fullmatch("[0-9]{4,13}", legacy[0])):
        return ""
    if len(set(direct + legacy)) != 1:
        return ""
    number = (direct or legacy)[0]
    if len(number) == 13:
        return "https://www.glassdoor.com/partner/jobListing.htm?jobListingId=" + number
    return f"https://{parts.netloc}{parts.path}?jl={number}"


def canonical(url: str) -> str:
    """Remove tracking parameters but retain identifiers in query strings."""
    if "glassdoor.com/" in url and (listing := glassdoor_listing(url)):
        url = listing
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
