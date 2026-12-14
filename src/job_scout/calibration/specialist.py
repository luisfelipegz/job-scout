"""Shadow D: only penalize explicit, unverified specialty requirements."""

import re

from job_scout.profile import Profile

SKILLS = (
    "quantum algorithms",
    "quantum computing",
    "quantum error correction",
    "robotics",
    "computer vision",
    "pharmaceutical development",
    "drug discovery",
    "medicinal chemistry",
    "protein design",
    "semiconductor fabrication",
    "photolithography",
    "thin film deposition",
    "electron microscopy",
    "production software engineering",
    "distributed production systems",
    "production infrastructure",
)
TERMS = r"\b(?:" + "|".join(SKILLS) + r")\b"
REQUIRED = r"\b(?:must (?:have|bring)|required(?: qualifications)?[: ]|requires? (?:prior |proven )?(?:experience|expertise)|minimum (?:of )?\d+\+? years)"
OPTIONAL = r"\b(?:preferred|optional|a plus|nice to have|bonus|desired|not require(?:d)?|no prior|not necessary|or|such as|including|e\.g\.)\b"


def shadow(
    body: str, profile: Profile, score: float | None, critical: bool = False
) -> tuple[float | None, list[str]]:
    if score is None or critical:
        return score, []
    known = set(profile.skills) | set(profile.experience) | set(profile.qualifications)
    gaps = set()
    optional_section = False
    for clause in re.split(r"[.!?;\n•]", body.lower()):
        for heading in re.finditer(
            r"\b(bonus|preferred|desired|optional|minimum|required|basic) (?:skills|qualifications|requirements)\b|\b(?:nice to have|what you bring)\b",
            clause,
        ):
            optional_section = heading[0].startswith(
                ("bonus", "preferred", "desired", "optional", "nice")
            )
        if optional_section:
            continue
        for term in re.finditer(TERMS, clause):
            before = clause[max(0, term.start() - 90) : term.start()]
            after = clause[term.end() : term.end() + 55]
            if re.search(OPTIONAL, before + " " + after):
                continue
            explicit = re.search(REQUIRED, before) and re.search(
                r"expertise|experience|proficien|speciali|background", before
            )
            if term[0] not in known and (
                explicit
                or re.search(
                    r"\b(?:deep|extensive|demonstrated|proven|advanced) (?:hands-on )?(?:expertise|experience|proficiency) (?:in|with) $",
                    before,
                )
                or re.match(r" (?:expertise |experience )?(?:is )?required\b", after)
            ):
                gaps.add(term[0])
    return (round(score * 0.8, 2) if gaps else score), sorted(gaps)
