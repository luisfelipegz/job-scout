"""Recruitee public raw XML offers. Do not follow links from the feed."""

import re
from html import unescape
from xml.etree import ElementTree as ET

import httpx

from job_scout.config import Company
from job_scout.models import FetchResult, JobPosting

from .common import (
    FetchError,
    description,
    failure,
    normalize_rows,
    request,
    text,
    valid_url,
)


def normalize(item: object, c: Company) -> JobPosting | None:
    if (
        not isinstance(item, ET.Element)
        or item.tag != "offer"
        or item.findtext("status") != "published"
    ):
        return None
    key, title, url = (text(item.findtext(k)) for k in ("id", "title", "careers-url"))
    if (
        not key
        or not title
        or not url
        or not valid_url(url)
        or not url.startswith("https://")
    ):
        return None
    places = []
    for loc in item.findall("locations/*") or [item]:
        place = ", ".join(
            dict.fromkeys(
                s
                for k in ("city", "state-code", "country")
                if (s := text(loc.findtext(k)))
            )
        )
        if place and place not in places:
            places.append(place)
    body = " ".join(
        v
        for k in ("description", "requirements")
        if (v := description(item.findtext(k)))
    )
    mode = next(
        (k for k in ("hybrid", "remote", "on-site") if item.findtext(k) == "true"), None
    )
    return JobPosting(
        "recruitee",
        c.board_id,
        key,
        c.name,
        unescape(title),
        url,
        "; ".join(places) or text(item.findtext("location")),
        body or None,
        text(item.findtext("department")),
        mode,
        employment_type=text(item.findtext("employment-type-code")),
    )


def fetch_jobs(company: Company, client: httpx.Client) -> FetchResult:
    if not re.fullmatch(r"[a-zA-Z0-9-]+", company.board_id):
        return failure("Invalid host")
    try:
        raw = request(
            client, f"https://{company.board_id}.recruitee.com/api/offers.xml", xml=True
        )
        if (
            not isinstance(raw, bytes)
            or len(raw) > 32_000_000
            or b"<!" in raw.replace(b"\0", b"").upper().replace(b"<![CDATA[", b"")
        ):
            return failure("Unsafe or oversized XML")
        root = ET.fromstring(raw)
    except (FetchError, ET.ParseError, ValueError):
        return failure("Could not load offers")
    if root.tag != "hash" or len(root) != 1 or root[0].tag != "offers":
        return failure("Missing offers")
    result = normalize_rows(list(root[0]), company, normalize)
    if len({j.job_id for j in result.jobs}) != len(result.jobs):
        return failure("Repeated offer ID")
    return result
