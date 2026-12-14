"""Practical fit-v3 gates. Hiring cohorts are separate from work authorization."""

import re

from job_scout.models import JobPosting
from job_scout.priority import Policy, Signal

_DATE = r"(?:(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?|spring|summer|fall|winter)\.?\s+)?(20\d{2})"
_WINDOW = re.compile(
    r"\b(?:graduating|graduate|graduation(?: date)?)\s+(?:between |from |in )?"
    + _DATE
    + r"\s*(?:and|to|through|[-–—])\s*"
    + _DATE
    + r"\b"
)
_COHORT = re.compile(
    r"\b(?:class of |graduating in |graduation (?:date )?in )" + _DATE + r"\b"
)
_STUDENT = re.compile(
    r"\b(?:currently enrolled in|must (?:currently )?be (?:currently )?enrolled|current (?:university |college |graduate |undergraduate )?student graduating|"
    r"(?:currently )?pursuing (?:an? |your )?(?:graduate degree|undergraduate degree|associate'?s?|bachelor'?s?|master'?s?|phd|msc|ms degree|degree in)|"
    r"must (?:be )?return(?:ing)? to (?:school|university|college))\b"
)
_OPTIONAL = re.compile(
    r"\b(?:preferred|not required|optional|no need to|need not|not necessarily|or (?:a )?(?:recent graduates?|equivalent|already graduated|have graduated|completed|graduates? welcome))\b"
)


def recruitment(
    job: JobPosting, policy: Policy, exclude_students: bool
) -> Signal | None:
    text = re.sub(r"ph\.d\.?", "phd", (job.description or "").lower().replace("’", "'"))
    text = re.sub(
        r"\b(jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec)\.(?=\s+20\d\d)",
        r"\1",
        text,
    )
    pending = None
    for clause in re.split(r"[.!?;\n•]", text):
        window = _WINDOW.search(clause) or _COHORT.search(clause)
        student = _STUDENT.search(clause)
        if not (student or window):
            continue
        evidence = student or window
        assert evidence
        context = clause[max(0, evidence.start() - 65) : evidence.end() + 115]
        if _OPTIONAL.search(context) or re.search(
            r"\b(?:(?:mentor|teach|supervise|support)(?:ing)? (?:students?|those)|not|no longer) (?:currently )?(?:pursuing|enrolled|graduating)",
            context,
        ):
            continue
        if re.search(r"\bor (?:currently (?:in )?a )?postdoc", context):
            pending = "Verify alternative postdoctoral pathway"
            continue
        if window:
            first, last = int(window[1]), int(window.groups()[-1])
            year = policy.graduation_year
            if year and first <= last and not first <= year <= last:
                return Signal(
                    "no",
                    policy.excessive,
                    f"Graduation outside stated cohort: {window.group()}",
                )
            pending = f"Verify graduation dates: {window.group()}"
        if student:
            if exclude_students:
                return Signal(
                    "no",
                    policy.excessive,
                    f"Active study required under student-only preference: {student.group()}",
                )
            pending = "Verify current enrollment"
    if re.search(
        r"completed to start full time in .{0,40}20\d\d|currently in a postdoctoral position",
        text,
    ):
        pending = "Verify graduate intake dates or postdoctoral pathway"
    if pending:
        return Signal("review", policy.unclear_seniority, pending)
    return None


def senior_scope(job: JobPosting) -> bool:
    """Require actual leadership duties in addition to advanced title evidence."""
    if not re.search(
        r"\b(?:staff|principal|senior|director|lead)\b", job.title, re.IGNORECASE
    ):
        return False
    text = (job.description or "").lower()
    if re.search(
        r"\b(?:entry.level|junior|all levels|open to new graduates)\b",
        job.title.lower(),
    ):
        return False
    agenda = False
    mentoring = False
    for clause in re.split(r"[.!?;\n•]", text):
        if _OPTIONAL.search(clause) or re.search(
            r"\b(?:will not|not expected|opportunity to|no expectation)\b", clause
        ):
            continue
        agenda |= bool(
            re.search(
                r"\b(?:(?:drive|own|define|set|shape) (?:the |our )?research (?:agenda|strategy|roadmap)|lead (?:critical |transformative |multiple |strategic )?research (?:initiatives|programs))\b",
                clause,
            )
        )
        mentoring |= bool(
            re.search(
                r"\bmentor (?:and (?:guide|develop) )?(?:other |junior |senior )?(?:researchers|scientists|engineers)\b",
                clause,
            )
        )
    return agenda and mentoring
