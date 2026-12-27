"""Plan upgrades from this run's feeds only. No fetching or persistence."""

import hashlib
import json
import re
from dataclasses import dataclass

from gmail_discovery import reference
from job_scout.config import Company
from job_scout.discovery import tags
from job_scout.employer_match import Confidence, Posting, Vacancy, match
from job_scout.models import JobPosting
from job_scout.posting_identity import role
from job_scout.skills.market import quality
from job_scout.views import Opportunity
from lead_bank import Lead, Submissions, suggested_cv
from lead_recovery import upgrade


def identity(job: JobPosting) -> str:
    return json.dumps([job.source, job.board_id, job.job_id])


@dataclass(frozen=True)
class Upgrade:
    original: Lead
    confidence: str
    evidence: tuple[str, ...]

    def unchanged(self, job: JobPosting, signature: str) -> bool:
        row = self.original
        return (
            row.get("Enrichment confidence") == self.confidence
            and row.get("Web settings") == signature
            and row.get("Employer URL") == job.url
            and row.get("Description SHA-256")
            == hashlib.sha256((job.description or "").encode()).hexdigest()
            and row.get("Employer vacancy") == identity(job)
            and row.get("Employer location") == job.location
            and row.get("Employer employment") == (job.employment_type or "")
        )


def query(row: Lead) -> Vacancy:
    # Never use Source keys written by a prior inferred match as corroboration.
    url = row["Application URL"]
    key = reference(url)
    provider, board, external = (
        json.loads(key)
        if key.startswith("[") and url.startswith("https://")
        else ("", "", "")
    )
    return Vacancy(
        row["Employer"],
        row["Job title"],
        row["Location"],
        url,
        provider,
        board,
        external,
        row.get("Verified requisition", ""),
        row.get("Employment type", ""),
        row.get("Degree", ""),
        row.get("Original publication", ""),
    )


def conflicting_details(row: Lead, job: JobPosting) -> bool:
    """Only explicit cohort, degree, work type and career-level contradictions."""
    title = row["Job title"].casefold()
    body = (job.description or "").casefold().replace("’", "'")
    alerts = json.loads(row.get("Gmail alerts") or "[]")
    level = " ".join(str(a.get("seniority") or "") for a in alerts).casefold()
    early = r"\b(?:entry.level|junior|new grad(?:uate)?)\b"
    senior = r"\b(?:senior|principal|staff|director)\b"
    if (re.search(early, level) and re.search(senior, title)) or (
        re.search(senior, level) and re.search(early, title)
    ):
        return True
    years = set(re.findall(r"\b20\d\d\b", title))
    cohorts = set(
        re.findall(
            r"\b(?:class of|must graduate in|graduation year:?) (20\d\d)\b", body
        )
    )
    if years and cohorts and not years.intersection(cohorts):
        return True
    if ("phd" in title and "master's only" in body) or (
        "master" in title and "phd only" in body
    ):
        return True
    return bool(
        re.search(r"\bfull.time\b", title)
        and re.search(
            r"contract|intern|part.time", job.employment_type or "", re.IGNORECASE
        )
    )


def plan(
    rows: list[Lead],
    jobs: list[JobPosting],
    boards: dict[tuple[str, str], Company],
    complete: set[tuple[str, str]],
    history: Submissions,
) -> tuple[dict[str, Upgrade], set[str]]:
    """Reserve matching roles even when evidence is insufficient for a safe upgrade."""
    pool: dict[str, Posting] = {}
    originals: dict[str, JobPosting] = {}
    blocked: set[str] = set()
    result: dict[str, Upgrade] = {}
    for job in jobs:
        board = (job.source, job.board_id)
        owner = boards.get(board)
        ref = identity(job)
        if not owner or job.company not in (owner.name, *owner.aliases):
            continue
        vacancy = Vacancy(
            job.company,
            job.title,
            job.location or "",
            job.url,
            job.source,
            job.board_id,
            job.job_id,
            job.requisition_id or "",
            job.employment_type or "",
            published=job.published_at.isoformat() if job.published_at else "",
        )
        posting = Posting(
            ref,
            vacancy,
            registered=True,
            official_url=True,
            description=quality(job.description) == "usable",
            stale=board not in complete,
        )
        if ref in originals and originals[ref] != job:
            blocked.add(ref)
        originals[ref] = job
        pool[ref] = posting
    for row in rows:
        if row.get("Evaluation") != "preliminary" and not row.get(
            "Enrichment confidence"
        ):
            continue
        q = query(row)
        outcome = match(q, pool.values())
        refs = {e.posting.ref for e in outcome.candidates}
        if outcome.classification not in (Confidence.CONFIRMED, Confidence.STRONG):
            blocked.update(refs)
            continue
        e = outcome.candidates[0]
        p = e.posting
        ref = p.ref
        level = "confirmed" if e.independent else "high"
        if (
            ref in result
            or conflicting_details(row, originals[ref])
            or (
                row.get("Source requisition ID")
                and p.job.requisition
                and row["Source requisition ID"] != p.job.requisition
            )
            or p.stale
            or not p.description
            or "compatible location" not in e.support
            or history.matches(q.company, q.title, {reference(q.url)})
            or row.get("Employer vacancy", ref) != ref
            or (
                row.get("Enrichment confidence") == "confirmed" and level != "confirmed"
            )
            or (
                level == "high"
                and role(q.company, q.title) != role(p.job.company, p.job.title)
            )
        ):
            blocked.add(ref)
            continue
        result[ref] = Upgrade(row, level, e.support)
    return {k: v for k, v in result.items() if k not in blocked}, blocked


def apply(row: Lead, full: Lead, decision: Upgrade, assessment: Opportunity) -> None:
    """Merge derived fields into a freshly reread row within the caller's transaction."""
    original = {
        k: row[k] for k in ("Employer", "Job title", "Location", "Application URL")
    }
    upgrade(row, full)
    row.update(original)
    job = assessment.job
    defaults = json.loads(row.get("Alert defaults") or "[]")
    row.setdefault(
        "Original discovery URL",
        defaults[3] if len(defaults) == 4 else original["Application URL"],
    )
    row.update(
        {
            "Enrichment confidence": decision.confidence,
            "Employer vacancy": identity(job),
            "Employer URL": job.url,
            "Employer location": job.location or "",
            "Employer employment": job.employment_type or "",
            "Enrichment evidence": json.dumps(decision.evidence),
            "Enrichment verified UTC": full["Retrieved UTC"],
        }
    )
    if assessment.queue not in ("priority", "review"):
        row["Enrichment excluded"] = "yes"
        row["Application queue"] = ""
    else:
        row.pop("Enrichment excluded", None)
    if not row.get("Qualification check") or row.get("Qualification check") == row.get(
        "Automatic concerns"
    ):
        row["Automatic concerns"] = row["Qualification check"] = assessment.reason or ""
    if not suggested_cv(row):
        areas = tags(job)
        for area, cv in (
            ("quantitative", "Quant"),
            ("ml", "ML"),
            ("statistics", "Data Science"),
            ("research", "Research"),
        ):
            if area in areas:
                row["Suggested CV"] = cv
                break
