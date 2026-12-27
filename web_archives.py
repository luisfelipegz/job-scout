"""Conservative reopening of an unambiguous, previously verified vacancy."""

import json
import sqlite3
from datetime import datetime
from pathlib import Path

import lead_recovery as recovery
from job_scout import storage
from job_scout.models import JobPosting
from job_scout.posting_identity import role
from lead_bank import Lead, Submissions, archive_origin
from web_enrichment import identity


def checks(root: Path) -> dict[str, dict[str, str]]:
    try:
        data = json.loads((root / "rolling/checks.json").read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def verified(row: Lead, check: dict[str, str]) -> bool:
    """Feed presence alone cannot resolve an earlier page retrieval failure."""
    if row.get("Archive reason") == "Confirmed closed":
        return True
    if not isinstance(check, dict) or check.get("state") not in {
        "Active",
        "Updated URL",
    }:
        return False
    try:
        return datetime.fromisoformat(check["checked"]) > datetime.fromisoformat(
            row["Archived UTC"]
        ) and storage.canonical(check["url"]) in recovery.identities(row)
    except (KeyError, TypeError, ValueError, AttributeError):
        return False


class Archives:
    def __init__(
        self,
        db: sqlite3.Connection,
        legacy: dict[int, str],
        evidence: dict[str, dict[str, str]],
    ):
        self.index: dict[str, set[int]] = {}
        self.allowed: dict[int, Lead] = {}
        self.tokens = legacy.copy()
        for key, raw, linked in db.execute(
            "SELECT job_id,fields,application_ref FROM leads"
        ):
            row = json.loads(raw)
            keys = recovery.identities(row)
            if (
                row.get("Source job ID")
                and row.get("Source board ID")
                and row.get("Source")
            ):
                self.tokens[key] = json.dumps(
                    [row["Source"], row["Source board ID"], row["Source job ID"]]
                )
            if key in self.tokens:
                keys.add(self.tokens[key])
            owner = key
            # A reconciled observation retains its evidence but is not a competing vacancy.
            if row.get("Duplicate of") and not linked and row["Duplicate of"].isdigit():
                target = int(row["Duplicate of"])
                if legacy.get(target) and legacy[target] == self.tokens.get(key):
                    owner = target
            for item in keys:
                self.index.setdefault(item, set()).add(owner)
            if (
                not linked
                and archive_origin(row) == "automatic"
                and row.get("Lead status") not in {"Applied", "Dismissed"}
                and not row.get("Alert hold")
                and not row.get("Duplicate of")
                and verified(row, evidence.get(str(key), {}))
            ):
                self.allowed[key] = row

    def match(
        self, job: JobPosting, complete: set[tuple[str, str]], history: Submissions
    ) -> Lead | None:
        if (job.source, job.board_id) not in complete:
            return None
        token = identity(job)
        matches = self.index.get(token, set()) | self.index.get(
            storage.canonical(job.url), set()
        )
        if len(matches) != 1:
            return None
        key = next(iter(matches))
        row = self.allowed.get(key)
        pair = role(job.company, job.title)
        if (
            row
            and self.tokens.get(key, token) == token
            and pair
            and not history.matches(
                row["Employer"], row["Job title"], recovery.identities(row)
            )
            and role(row["Employer"], row["Job title"]) == pair
        ):
            return row
        return None


def reopen(old: Lead, fresh: Lead) -> Lead:
    row = old.copy()
    row["Prior automatic archive"] = json.dumps(old, sort_keys=True)
    recovery.upgrade(row, fresh)
    for field in (
        "Employer",
        "Job title",
        "Location",
        "Application URL",
        "Qualification check",
    ):
        if field in old:
            row[field] = old[field]
    row["Archived UTC"] = row["Archive reason"] = ""
    if row["Lead status"] == "Archived":
        row["Lead status"] = "New"
    return row
