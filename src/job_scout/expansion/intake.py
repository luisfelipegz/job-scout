"""Private employer intake from published directory links and authorized exports."""

import csv
import gzip
import json
import os
import re
import time
from collections.abc import Iterator
from dataclasses import asdict
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from job_scout.config import Company, load_companies
from job_scout.discovery import PATTERNS
from job_scout.registry import HOSTS
from job_scout.retrieval import retrieve

ROOT = Path("private/wide")


def resolve(url: str) -> tuple[str, str] | None:
    try:
        parsed = urlsplit(url)
        host = parsed.hostname or ""
        if parsed.scheme != "https" or parsed.netloc.lower() != host:
            return None
    except ValueError:
        return None
    board = parsed.path.split("/")[1] if parsed.path.startswith("/") else ""
    provider = next((p for p, h in HOSTS.items() if host in h), "")
    if host == "apply.workable.com":
        provider = "workable"
    if host.endswith(".recruitee.com"):
        provider = "recruitee"
        board = host.removesuffix(".recruitee.com")
    if not provider or not re.fullmatch(
        r"[a-zA-Z0-9_-]+",
        board.replace(".", "_")
        if provider == "ashby" and all(board.split("."))
        else board,
    ):
        return None
    if board.lower() in ("embed", "jobs", "careers", "j", "api", "job", "www"):
        return None
    return provider, board


def key(name: str) -> str:
    return re.sub(
        "[^a-z0-9]",
        "",
        re.sub(r"\b(inc|corp|llc|ltd|corporation)\.?$", "", name.lower().strip()),
    )


def entries(path: Path) -> Iterator[dict[str, Any]]:
    with path.open(encoding="utf-8-sig") as f:
        if path.suffix == ".csv":
            yield from csv.DictReader(f)
        else:
            yield from json.load(f)


def candidates(files: list[Path]) -> dict[str, dict[str, Any]]:
    found: dict[str, dict[str, Any]] = {}
    for path in files:
        for row in entries(path):
            name = (row.get("company_name") or row.get("company") or "").strip()
            if not key(name) or not name.isprintable():
                continue
            for field in ("application_url", "careers_url", "url"):
                url = row.get(field) or ""
                pair = resolve(url)
                if not pair:
                    continue
                p, b = pair
                id = f"{p}:{b.lower()}"
                item = found.setdefault(
                    id,
                    {
                        "name": name,
                        "board": b,
                        "provider": p,
                        "url": url,
                        "domain": row.get("domain") or None,
                        "source": path.name,
                        "referral": row.get("url"),
                        "names": [],
                        "priority": 0,
                    },
                )
                if name not in item["names"]:
                    item["names"].append(name)
                item["priority"] = max(
                    item["priority"],
                    int(
                        any(
                            pt.search(row.get("title") or "")
                            for pt in PATTERNS.values()
                        )
                    )
                    + int(path.suffix == ".csv") * 2,
                )
                break
    return found


def save(path: Path, value: Any) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, default=str))
    tmp.replace(path)


def probe(files: list[Path], limit: int) -> None:
    from job_scout.providers import PROVIDERS

    ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    original = load_companies(Path("private/config.toml"))
    existing = {(c.provider, c.board_id.lower()) for c in original}
    names = {key(n) for c in original for n in (c.name, *c.aliases)}
    if len(files) == 1 and files[0].name == "combined.json":
        records = json.loads(files[0].read_text())
        for token, r in records.items():
            if (
                resolve(r["url"]) != (r["provider"], r["board"])
                or token != r["provider"] + ":" + r["board"].lower()
            ):
                raise ValueError("Invalid directory link")
    else:
        records = candidates(files)
    save(ROOT / "directory.json", records)
    queue = []
    for id, r in sorted(records.items(), key=lambda pair: -pair[1]["priority"]):
        p, b = r["provider"], r["board"]
        if p not in PROVIDERS or (p, b.lower()) in existing or key(r["name"]) in names:
            continue
        path = ROOT / (id + ".json.gz")
        if path.exists() and time.time() - path.stat().st_mtime < 86400:
            if p != "workable":
                continue
            with gzip.open(path, "rt") as previous:
                if "Overlapping records" not in json.load(previous)["feed"]["errors"]:
                    continue
        queue.append(Company(r["name"], b, p, focused=True))
    for c, feed in retrieve(queue[:limit]):
        path = ROOT / f"{c.provider}:{c.board_id.lower()}.json.gz"
        tmp = path.with_suffix(".part")
        with gzip.open(tmp, "wt") as out:
            json.dump(
                {"company": asdict(c), "at": time.time(), "feed": asdict(feed)},
                out,
                default=str,
            )
        tmp.replace(path)
        print(
            c.provider, c.board_id, feed.status, len(feed.jobs), feed.errors, flush=True
        )


if __name__ == "__main__":
    import sys

    os.umask(0o077)
    probe([Path(s) for s in sys.argv[2:]], int(sys.argv[1]))
