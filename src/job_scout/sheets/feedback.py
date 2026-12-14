"""Conservative annotations for private, user-authored lead notes."""

import re

# Specific practical restrictions take precedence over transferable skill mentions.
_RULES = (
    (
        "work_authorization",
        r"visa(s)?|sponsor(ship|ing|s)?|work authori[sz]ation|citizenship|green card",
    ),
    ("employment_type", r"contract(or|ing)?|freelance|temporary|part[- ]time|1099"),
    (
        "eligibility",
        r"ineligible|not eligible|student[- ]only|currently enrolled|current enrollment|current student|security clearance|required enrollment",
    ),
    (
        "seniority",
        r"too senior|senior[- ]level|too much (professional |industry )?experience|people management|seniority|too many years",
    ),
    ("preference", r"not interested|no interest|don['’]t want|not my preference"),
    (
        "technical",
        r"technical (skill )?gap|technical mismatch|missing (required )?(skills?|expertise)|lack (of )?(experience|expertise) (in|with)|not enough experience (in|with)|no experience (in|with)",
    ),
)


def classify(note: str) -> str:
    for reason, pattern in _RULES:
        if re.search(r"\b(?:" + pattern + r")\b", note, re.IGNORECASE):
            return reason
    return "other"
