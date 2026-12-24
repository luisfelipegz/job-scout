"""Build private historical technical examples, without invoking discovery or scoring."""

import csv
import hashlib
import json
import re
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from job_scout import registry
from job_scout.skills.extract import extract
from job_scout.skills.market import quality
from skill_bank import INVENTORY, OVERRIDES, load_skills

ROOT = INVENTORY.parent
HUMAN = "human-v1/relevance_labels.csv"
TOP = "reviewed-top30/v1/labels.csv"
CASES = "reviewed-top30/v1/cases.csv"
H1 = "h1/2026-12-14/preference-filtered/historical-human.csv"
REVIEW = "h1/2026-12-14/preference-filtered/review.md"
REFRESH = "refresh-20261222/feedback.json"
SNAPSHOT = "refresh-20261222/after.sqlite3"
VERSION = "technical-1"


def digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def checksum(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def read_db(path: Path) -> sqlite3.Connection:
    if Path(str(path) + "-wal").exists():
        raise ValueError("Use a quiet, checkpointed snapshot")
    db = sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)
    db.row_factory = sqlite3.Row
    return db


@dataclass(frozen=True)
class Event:
    source: str
    key: str
    rating: int
    job: int | None
    group: int | None
    employer: str = ""
    title: str = ""
    description: str = ""
    text_source: str = ""
    review_date: str | None = None
    eligibility_only: bool = False
    employer_group: str = ""
    rubric: str = "historical technical 0–3"

    def __post_init__(self) -> None:
        if self.rating not in range(4):
            raise ValueError("Invalid historical grade")


def events(root: Path) -> list[Event]:
    def rows(name: str) -> list[dict[str, str]]:
        with (root / name).open(newline="", encoding="utf-8-sig") as stream:
            return list(csv.DictReader(stream))

    with closing(read_db(root / INVENTORY.name)) as db:
        groups, _ = registry.link(db, persist=False)
        jobs = {
            r["id"]: dict(r)
            for r in db.execute("""
        SELECT id,employer,source||':'||board||':'||external_id AS natural_id,
        json_extract(posting,'$.company') AS company,json_extract(posting,'$.title') AS title,
        json_extract(posting,'$.url') AS url FROM jobs JOIN sources USING(source,board)""")
        }
    natural = {j["natural_id"]: i for i, j in jobs.items()}
    urls: dict[str, list[int]] = defaultdict(list)
    for i, j in jobs.items():
        urls[j["url"]].append(i)

    result: list[Event] = []

    def add(
        source: str,
        key: str,
        grade: str | int,
        i: int | None,
        company: str,
        title: str,
        body: str,
        text_source: str,
        date: str | None = None,
        eligibility: bool = False,
    ) -> None:
        if i is not None and (jobs[i]["company"], jobs[i]["title"]) != (company, title):
            raise ValueError(f"Identity drift in {source} at {key}")
        result.append(
            Event(
                source,
                key,
                int(grade),
                i,
                groups[i] if i else None,
                company,
                title,
                body,
                text_source,
                date or None,
                eligibility,
                str(jobs[i]["employer"]) if i else "",
            )
        )

    for r in rows(HUMAN):
        add(
            HUMAN,
            r["id"],
            r["label"],
            natural.get(r["id"]),
            r["company"],
            r["title"],
            r["description"],
            HUMAN + "#" + r["id"],
        )
    cases = {r["id"]: r for r in rows(CASES)}
    for r in rows(TOP):
        key = r["job_id"]
        case = cases[key]
        if case["title"] != r["title"] or int(case["label"]) != int(r["user_rating"]):
            raise ValueError("Inconsistent review snapshot")
        add(
            TOP,
            key,
            r["user_rating"],
            int(key),
            r["employer"],
            r["title"],
            case["description"],
            CASES + "#" + key,
            r["review_date"],
        )
    sections = dict(
        re.findall(
            r"^## (H\d+) · .*?\n\n(.*?)(?=^## H\d+ · |\Z)",
            (root / REVIEW).read_text(),
            re.MULTILINE | re.DOTALL,
        )
    )
    for r in rows(H1):
        key = r["pilot_id"]
        _, sep, body = sections[key].partition(r["url"] + "\n\n")
        if not sep or r["technical_evidence_grade"] not in ("", r["original_rating"]):
            raise ValueError("Invalid H1 evidence")
        ids = urls[r["url"]]
        add(
            H1,
            key,
            r["original_rating"],
            ids[0] if len(ids) == 1 else None,
            r["employer"],
            r["title"],
            body.strip(),
            REVIEW + "#" + key,
            eligibility=not r["technical_evidence_grade"],
        )
    data = json.loads((root / REFRESH).read_text())
    with closing(read_db(root / SNAPSHOT)) as db:
        for key, grade in data["grades"].items():
            if not key.isdecimal():
                add(REFRESH, key, grade, None, "", "", "", "", data["date"])
                continue
            row = db.execute(
                "SELECT posting FROM jobs WHERE id=?", (int(key),)
            ).fetchone()
            j = json.loads(row[0])
            if jobs[int(key)]["natural_id"] != ":".join(
                [j["source"], j["board_id"], j["job_id"]]
            ):
                raise ValueError("Refresh snapshot identity mismatch")
            add(
                REFRESH,
                key,
                grade,
                int(key),
                j["company"],
                j["title"],
                j["description"],
                SNAPSHOT + "#jobs/" + key,
                data["date"],
            )
    return result


def reconcile(data: list[Event]) -> dict[str, list[dict[str, Any]]]:
    output: dict[str, list[dict[str, Any]]] = {
        name: [] for name in ("examples", "excluded", "conflicts", "duplicates")
    }
    grouped: dict[int, list[Event]] = defaultdict(list)
    for e in data:
        if e.group is None or e.eligibility_only:
            reason = "unlinked" if e.group is None else "eligibility_only"
            output["excluded"].append(dict(asdict(e), reason=reason))
        else:
            grouped[e.group].append(e)
    for group, items in sorted(grouped.items()):
        if len({e.rating for e in items}) > 1:
            output["conflicts"].extend(
                dict(asdict(e), reason="conflicting_grades") for e in items
            )
            continue
        # Source order favors original worksheets over later refresh snapshots.
        selected = next((e for e in items if quality(e.description) == "usable"), None)
        if selected is None:
            output["excluded"].extend(
                dict(asdict(e), reason="no_usable_snapshot") for e in items
            )
            continue
        for e in items:
            if e is not selected:
                output["duplicates"].append(
                    dict(asdict(e), reason="same_grade", retained_group=group)
                )
        requirements = {
            k: asdict(v)
            for k, v in extract(selected.description).items()
            if v.kind != "context"
        }
        output["examples"].append(
            dict(
                asdict(selected),
                description_group=digest(
                    " ".join(selected.description.casefold().split())
                ),
                requirements=requirements,
                missing={
                    "review_date": not selected.review_date,
                    "requirements": not requirements,
                    "description": False,
                },
            )
        )
    return output


def build() -> None:
    sources = [
        ROOT / name
        for name in (
            INVENTORY.name,
            OVERRIDES,
            HUMAN,
            TOP,
            CASES,
            H1,
            REVIEW,
            REFRESH,
            SNAPSHOT,
        )
    ]
    sources.extend(sorted((ROOT / "qualification/support-1").glob("*/*.*json")))
    sources.extend(sorted((ROOT / "qualification/support-1").glob("*/review.md")))

    def hashes() -> dict[str, str]:
        return {str(p.relative_to(ROOT)): checksum(p) for p in sources if p.exists()}

    before = hashes()
    data = events(ROOT)
    outputs = reconcile(data)
    examples = outputs["examples"]
    skills = [
        {
            "id": s.identity,
            "name": s.name,
            "practical": s.practical_value,
            "theoretical": s.theoretical_value,
            "practical_confirmed": s.confirmed,
            "theoretical_confirmed": s.theory_confirmed,
        }
        for s in sorted(load_skills(), key=lambda s: s.identity)
    ]
    if hashes() != before or sum(map(len, outputs.values())) != len(data):
        raise ValueError("Source drift or event count mismatch")
    linked = [e.group for e in data if e.group is not None]
    manifest = {
        "version": VERSION,
        "sources": before,
        "configuration": {
            "source_order": [HUMAN, TOP, H1, REFRESH],
            "rubric": "0–3 historical technical",
            "identity": "registry.link(persist=False)",
            "text": "first usable archived description",
            "description_group": "casefold and collapse whitespace; SHA-256",
            "split": None,
        },
        "raw": len(data),
        "linked": len(linked),
        "distinct": len(set(linked)),
        "counts": {k: len(v) for k, v in outputs.items()},
        "labels": Counter(e["rating"] for e in examples),
        "reasons": Counter(
            e["reason"] for k, v in outputs.items() if k != "examples" for e in v
        ),
        "missing": {
            k: sum(e["missing"][k] for e in examples)
            for k in ("review_date", "requirements", "description")
        },
        "conflict_groups": len({e["group"] for e in outputs["conflicts"]}),
        "repeated_groups": sum(n > 1 for n in Counter(linked).values()),
        "description_groups": len({e["description_group"] for e in examples}),
        "employer_groups": len({e["employer_group"] for e in examples}),
        "skills": len(skills),
    }
    outputs["skills"] = skills
    files = {
        k + ".jsonl": "".join(
            json.dumps(r, sort_keys=True, ensure_ascii=False) + "\n" for r in v
        )
        for k, v in outputs.items()
    }
    manifest["sha256"] = {k: digest(v) for k, v in files.items()}
    files["manifest.json"] = json.dumps(manifest, sort_keys=True, indent=2) + "\n"
    folder = ROOT / "training" / VERSION / digest(files["manifest.json"])[:16]
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    for name, text in files.items():
        path = folder / name
        if path.exists():
            if checksum(path) != digest(text):
                raise ValueError("Existing artifact differs")
        else:
            with path.open("x") as stream:
                stream.write(text)
    print(folder)
    print(
        {
            k: v
            for k, v in manifest.items()
            if k not in ("sources", "sha256", "configuration")
        }
    )


if __name__ == "__main__":
    build()
