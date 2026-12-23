"""Local-only conversion of permitted public directories and personal alerts."""

import csv
import re
import tarfile
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import urlsplit

from job_scout.expansion.intake import ROOT, candidates, entries, key, resolve, save


def companies(archive: Path) -> Iterator[dict[str, str]]:
    # Never extract paths, run frontmatter or request arbitrary company URLs.
    with tarfile.open(archive) as tar:
        for member in tar:
            if (
                not member.isfile()
                or member.size > 200000
                or not re.search(r"/src/companies/[^/]+\.md$", member.name)
            ):
                continue
            f = tar.extractfile(member)
            if not f:
                continue
            parts = f.read().decode("utf-8", "replace").split("---", 2)
            if len(parts) != 3:
                continue
            fields = {
                k: v.strip().strip("'\"")
                for k, v in re.findall(
                    r"^(title|website|careers_url): *(.*)$", parts[1], re.MULTILINE
                )
            }
            if not fields.get("title") or not fields.get("website", "").startswith(
                "https://"
            ):
                continue
            yield {
                "company": fields["title"],
                "domain": urlsplit(fields["website"]).hostname or "",
                "careers_url": fields.get("careers_url", ""),
            }


def merge(paths: list[Path], root: Path = ROOT) -> None:
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    directory = root / "remote.csv"
    if (root / "remote.tar.gz").exists():
        with directory.open("w") as f:
            w = csv.DictWriter(f, fieldnames=["company", "domain", "careers_url"])
            w.writeheader()
            w.writerows(companies(root / "remote.tar.gz"))
        paths = [*paths, directory]
    records = candidates(paths)
    lookup: dict[str, list[str]] = {}
    for id, r in records.items():
        for n in r["names"]:
            lookup.setdefault(key(n), []).append(id)
    unresolved = []
    for path in paths:
        if path.suffix != ".csv":
            continue
        for row in entries(path):
            name = key(row.get("company") or "")
            if not name:
                continue
            ids = sorted(set(lookup.get(name, [])))
            if len(ids) == 1 and len(name) > 3:
                entry = records[ids[0]]
                if row.get("domain"):
                    entry["domain"] = row["domain"].lower().removeprefix("www.")
                    entry["domain_evidence"] = path.name
                    entry["official_careers_candidate"] = row.get("careers_url")
                if row.get("url"):
                    entry.setdefault("referrals", []).append(row)
            if not any(
                resolve(row.get(k) or "")
                for k in ("application_url", "careers_url", "url")
            ):
                unresolved.append(dict(row, source=path.name, candidate_boards=ids))
    save(root / "unresolved.json", unresolved)
    save(root / "combined.json", records)


if __name__ == "__main__":
    import os
    import sys

    os.umask(0o077)
    merge([Path(a) for a in sys.argv[1:]])
