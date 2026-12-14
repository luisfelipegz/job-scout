"""Provider-independent records for one retrieval."""

from dataclasses import dataclass
from datetime import datetime
from typing import Literal


@dataclass(frozen=True)
class JobPosting:
    source: str
    board_id: str
    job_id: str
    company: str
    title: str
    url: str
    location: str | None = None
    description: str | None = None
    department: str | None = None
    workplace_type: str | None = None
    published_at: datetime | None = None
    updated_at: datetime | None = None
    requisition_id: str | None = None
    employment_type: str | None = None


@dataclass(frozen=True)
class FetchResult:
    jobs: tuple[JobPosting, ...]
    status: Literal["complete", "partial", "failed"]
    received_count: int
    invalid_count: int
    errors: tuple[str, ...] = ()
