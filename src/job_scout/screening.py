"""Employment evidence used outside technical scoring."""

import re
import tomllib
from pathlib import Path

from job_scout.expansion.options import Access, eligibility
from job_scout.models import JobPosting


def access_for(profile: Path) -> Access:
    path = profile.parent / "h1/access.toml"
    if not path.exists():
        return Access()
    data = tomllib.loads(path.read_text())
    if any(k not in Access.__annotations__ or type(v) != bool for k, v in data.items()):
        raise ValueError("Invalid private access settings")
    return Access(**data)


def contract(job: JobPosting) -> bool:
    if re.search(
        r"\b(?:contractor|contract|temporary|freelance)\b",
        job.employment_type or "",
        re.IGNORECASE,
    ):
        return True
    title = job.title
    if re.search(
        r"\b(?:contractor|freelance|temporary|contract(?:ual)?)\b", title, re.IGNORECASE
    ) and not re.search(
        r"\bcontract (?:manager|administrator|specialist|negotiator|management|law)\b|\bcontracts? counsel\b",
        title,
        re.IGNORECASE,
    ):
        return True
    return bool(
        re.search(
            r"\b(?:this (?:role|position|job|engagement) is |this is |working as |hiring |employment type\s*:\s*)(?:an? )?(?:independent |temporary |fixed.term |\d+[- ]months? )?(?:contract(?:or)?|freelance|temporary (?:position|role))\b|\b(?:1099 contractor|\d+[- ]month contract (?:role|position))\b",
            job.description or "",
            re.IGNORECASE,
        )
    )


def restrictions(job: JobPosting, access: Access) -> tuple[str, dict[str, str]]:
    return eligibility(job.title + "\n" + (job.description or ""), access)
