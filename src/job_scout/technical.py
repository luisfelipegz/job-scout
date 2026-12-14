"""Evidence-sensitive technical ranking. No shortlist or eligibility inputs."""

import re
from dataclasses import replace

from job_scout.classification import classify, match
from job_scout.models import JobPosting
from job_scout.preferences import Search
from job_scout.profile import Profile
from job_scout.ranking import SKILLS, Component, Fit, score

# Restrict specialist gaps to titles or explicit requirements.
SPECIALTIES = (
    "optics",
    "optical design",
    "photonic design",
    "photonics",
    "tcad",
    "graphene",
    "power electronics",
    "power converters",
    "embedded control",
    "mechanical engineering",
    "thermal engineering",
    "cad",
    "fpga",
    "verilog",
    "midtraining",
    "distillation",
    "molecular modeling",
    "computational chemistry",
    "computational chemist",
    "protein engineering",
    "plasma physics",
    "quantum computing",
    "ai safety",
    "large-scale gpu training",
    "force field",
    "lithography",
)
RELATED = {
    "experimental design": ("hypothesis testing", "design experiments"),
    "experimentation": ("hypothesis testing", "experimental design"),
    "statistical simulation": ("monte carlo",),
    "scientific computing": ("numerical simulation", "numerical methods"),
    "model evaluation": ("model validation", "model benchmarking"),
    "computational research": ("research software",),
}
_DEPTH = {"skills": 4, "role": 2, "experience": 3, "qualifications": 1}


def technical_text(body: str) -> str:
    text = re.sub(r"https?://\S+", "", body)
    text = re.sub(r"\bexcel\s+(?=at|in|as|by|and|within)|\bexcel(?=[,.!])", "", text)
    text = re.sub(
        r"\b(?:our (?:work|mission|company)|we are (?:a|an) |about (?:us|the company)\b|we (?:offer|provide) benefits|equal opportunity employer)[^.!?\n]*",
        "",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(
        r"\b(?:electrical|power|magnetic) transformers?\b|(?<=inductors, )transformers\b",
        "",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(
        r"\bmanage(?= (?:a |the |our )?(?:team|people|engineers|researchers|direct reports))",
        "",
        text,
        flags=re.IGNORECASE,
    )
    return text


def _alternatives(body: str, profile: Profile) -> set[str]:
    """Avoid charging missing tools in a satisfied example or alternative list."""

    terms = sorted(set(SKILLS) | set(profile.skills) | {"r"}, key=len, reverse=True)
    tool = r"(?<!\w)(?:" + "|".join(map(re.escape, terms)) + r")(?!\w)"
    ignored = set()
    remaining = body
    for group in re.finditer(
        tool + r"(?:\s*(?:,\s*(?:or\s+)?|/|\bor\b)\s*" + tool + r")+",
        body,
        re.IGNORECASE,
    ):
        prefix = body[max(0, group.start() - 40) : group.start()]
        if not re.search(r"/|\bor\b", group.group(), re.IGNORECASE) and not re.search(
            r"e\.g\.|such as|programming\s*\(", prefix, re.IGNORECASE
        ):
            continue
        names = {x.lower() for x in re.findall(tool, group.group(), re.IGNORECASE)}
        if names.intersection(profile.skills):
            ignored.update(names - profile.skills.keys())
            remaining = remaining.replace(group.group(), " ")
    return {name for name in ignored if not match(remaining, (name,))}


def technical(job: JobPosting, profile: Profile, search: Search) -> Fit:
    body = technical_text(job.description or "")
    clean = replace(job, description=body)
    original = score(clean, classify(clean, search), profile)
    parts = original.components.copy()
    alternatives = _alternatives(body, profile)
    skills = parts["skills"]
    waived = tuple(x for x in skills.gaps if x.split(" (")[0] in alternatives)
    parts["skills"] = Component(
        skills.matches,
        tuple(x for x in skills.gaps if x not in waived),
        skills.unknown
        + tuple("alternative satisfied: " + x.split(" (")[0] for x in waived),
    )
    exp = parts["experience"]
    known = set(profile.experience) | set(profile.skills)
    related = tuple(
        x for x in exp.gaps if known.intersection(RELATED.get(x.split(" (")[0], ()))
    )
    gaps = [x for x in exp.gaps if x not in related]
    # A vocabulary gap on its own cannot establish a measurable match.
    if original.score is None:
        return replace(original, version="fit-v2")
    for term in SPECIALTIES:
        if term in known or any(x.startswith(term + " (") for x in gaps):
            continue
        if match(job.title, (term,)) or re.search(
            r"\b(?:required|must have|expertise in|experience (?:in|with))\b[^.!?\n]{0,45}\b"
            + re.escape(term)
            + r"\b",
            body,
            re.IGNORECASE,
        ):
            gaps.append(term + " (specialization unverified)")
    parts["experience"] = Component(
        exp.matches + tuple(x.split(" (")[0] + " (transferable)" for x in related),
        tuple(gaps),
        tuple(x for x in exp.unknown if not gaps or not x.startswith("No recognized")),
    )
    return _combine(parts, profile)


def _combine(parts: dict[str, Component], profile: Profile) -> Fit:
    """Discount sparse positive evidence and discount incidental gaps."""
    active = {
        n: profile.weights[n]
        for n, c in parts.items()
        if c.score is not None and profile.weights[n]
    }
    total = sum(active.values())
    coverage = total / sum(profile.weights.values())
    points = {}
    for name, weight in active.items():
        part = parts[name]
        hits = sum(0.5 if "(transferable)" in x else 1.0 for x in part.matches)
        misses = sum(
            2.0
            if "specialization unverified" in x
            else 1.0
            if "(required)" in x or "proficiency exceeds" in x
            else 0.25
            for x in part.gaps
        )
        depth = min(1, hits / _DEPTH[name])
        quality = hits / (hits + misses)
        points[name] = (
            100
            * weight
            / total
            * quality
            * (0.5 + 0.5 * depth)
            * (0.5 + 0.5 * coverage)
        )
    return Fit(
        round(sum(points.values()), 2) if total else None,
        coverage,
        parts,
        points,
        "fit-v2",
    )


def technical_order(job: JobPosting, fit: Fit) -> tuple[float, float, int, str]:
    return (
        -(fit.score if fit.score is not None else -1),
        -fit.coverage,
        -sum(len(c.matches) for c in fit.components.values()),
        job.job_id,
    )
