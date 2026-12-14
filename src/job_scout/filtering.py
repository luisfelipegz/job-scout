"""Keep relevance decisions independent of configured hard constraints."""

import re
from dataclasses import dataclass

from job_scout.classification import classify, match
from job_scout.eligibility import Assessment, Status, assess
from job_scout.models import JobPosting
from job_scout.preferences import Search

# Existing search files used these role labels in the combined exclusion list.
_ROLE_WORDS = {
    "intern",
    "interns",
    "internship",
    "internships",
    "student",
    "students",
    "manager",
    "managers",
}


def _student_role(job: JobPosting) -> bool:
    if match(
        job.title,
        (
            "student worker",
            "working student",
            "student assistant",
            "student only",
            "student researcher",
        ),
    ):
        return True
    for clause in re.split(r"[.!?;\n]", job.description or ""):
        if match(
            clause,
            (
                "not required",
                "no enrollment",
                "or equivalent",
                "or recent graduates",
                "preferred",
            ),
        ):
            continue
        if re.search(
            r"\b(?:(?:must (?:currently )?be|are required to be) (?:currently )?enrolled in (?:an? )?(?:college|university|degree|graduate|undergraduate|accredited|bachelor|master|phd)|"
            r"(?:must be|open only to) (?:an? )?(?:current |graduate |undergraduate |full.time )?students?|"
            r"(?<!no )(?:student |university |college )enrollment (?:is )?required)\b",
            clause,
            re.IGNORECASE,
        ):
            return True
    return False


@dataclass(frozen=True)
class Decision:
    categories: dict[str, str]
    eligibility: Assessment
    exclusions: tuple[str, ...]
    notes: tuple[str, ...]


def evaluate(job: JobPosting, search: Search) -> Decision:
    categories = classify(job, search)
    eligibility = assess(job, search.constraints)
    excluded = []
    notes = []
    if search.categories and not set(search.categories).intersection(categories):
        # Unclassified technical roles with no body can be missing decisive evidence.
        if (
            not job.description
            and not categories
            and match(
                job.title,
                ("engineer", "scientist", "analyst", "researcher", "developer"),
            )
        ):
            notes.append("category unclear without description")
        else:
            excluded.append("no target category matched")
    if match(job.title, search.exclude_titles):
        excluded.append("excluded title phrase matched")
    if search.exclude_student_only and _student_role(job):
        excluded.append("student role or explicit enrollment requirement")
    for index, keyword in enumerate(search.exclude, 1):
        if match(job.title, (keyword,)):
            excluded.append(f"excluded keyword {index} matched title")
            break
        if keyword.lower() not in _ROLE_WORDS and match(
            job.description or "", (keyword,)
        ):
            excluded.append(f"excluded keyword {index} matched description")
            break
    if search.include and not (
        match(job.title, search.include) or match(job.description or "", search.include)
    ):
        if job.description:
            excluded.append("no inclusion phrase matched")
        else:
            notes.append("inclusion uncertain without description")
    if eligibility.status == Status.INELIGIBLE:
        excluded.append("hard constraint failed")
    elif eligibility.status == Status.UNKNOWN and search.exclude_unknown:
        excluded.append("unknown excluded by configuration")
    return Decision(categories, eligibility, tuple(excluded), tuple(notes))
