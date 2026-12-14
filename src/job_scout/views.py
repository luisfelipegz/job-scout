"""Shared ranking and shortlist semantics for live and offline use."""

from dataclasses import dataclass

from job_scout.filtering import Decision
from job_scout.models import JobPosting
from job_scout.priority import Policy, Priority
from job_scout.ranking import Fit
from job_scout.technical import technical_order


@dataclass(frozen=True)
class Opportunity:
    job: JobPosting
    decision: Decision
    fit: Fit
    priority: Priority
    queue: str = ""
    reason: str = ""

    def shortlisted(self, policy: Policy) -> bool:
        return (
            not self.decision.exclusions
            and not self.priority.unsuitable(policy)
            and self.fit.score is not None
            and self.fit.score >= policy.relevant_score
        )


def select(rows: list[Opportunity], view: str, policy: Policy) -> list[Opportunity]:
    def key(row: Opportunity) -> tuple[float, float, int, str]:
        return technical_order(row.job, row.fit)

    if view == "audit":
        return list(rows)
    ordered = sorted(rows, key=key)
    if view in ("priority", "review"):
        return sorted(
            (r for r in ordered if r.queue == view),
            key=lambda r: -(r.priority.value or 0),
        )
    if view == "application":
        return sorted(
            (r for r in ordered if r.shortlisted(policy)),
            key=lambda r: -(r.priority.value or 0),
        )
    if view == "unsuitable":
        return [
            r
            for r in ordered
            if not r.shortlisted(policy)
            and r.fit.score is not None
            and r.fit.score >= policy.relevant_score
        ]
    return ordered
