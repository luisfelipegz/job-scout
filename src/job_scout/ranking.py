"""Deterministic posting-to-profile overlap. No eligibility inputs."""

import re
from dataclasses import dataclass

from job_scout.classification import match
from job_scout.models import JobPosting
from job_scout.profile import LEVEL, Profile

VERSION = "fit-v1"
SKILLS = (
    "python",
    "sql",
    "numpy",
    "pytorch",
    "tensorflow",
    "statistics",
    "c++",
    "java",
    "javascript",
    "typescript",
    "react",
    "webgl",
    "css",
    "html",
    "rust",
    "scala",
    "go",
    "cuda",
    "mpi",
    "julia",
    "matlab",
    "spark",
    "kubernetes",
    "terraform",
    "excel",
    "pandas",
    "scikit-learn",
    "jax",
    "docker",
    "aws",
    "linux",
)
DOMAINS = (
    "machine learning",
    "data analysis",
    "optimization",
    "forecasting",
    "statistical simulation",
    "scientific computing",
    "reinforcement learning",
    "computer vision",
    "model evaluation",
    "natural language processing",
    "experimental design",
    "numerical methods",
    "parallel computing",
    "data engineering",
    "distributed systems",
    "robotics",
    "embedded systems",
    "experimentation",
    "computational research",
    "computer graphics",
    "web development",
    "cloud infrastructure",
    "financial modeling",
    "software testing",
    "frontend",
    "backend",
)
DUTIES = (
    "simulation",
    "research",
    "recruiting",
    "customer support",
    "sales",
    "product management",
    "optimization",
    "maintain",
    "manage",
    "sell",
    "recruit",
    "deploy",
    "monitor",
    "reporting",
    "evaluate models",
    "develop models",
    "build pipelines",
    "automate",
    "design experiments",
)
QUALIFICATIONS = (
    "phd",
    "master's degree",
    "bachelor's degree",
    "publications",
    "certification",
    "patents",
)
ALIASES = {
    "phd": ("ph.d.", "ph.d", "doctorate"),
    "master's degree": ("masters degree", "master’s degree"),
    "bachelor's degree": ("bachelors degree", "bachelor’s degree"),
    "statistics": ("statistical analysis",),
    "scikit-learn": ("sklearn",),
    "c++": ("cpp",),
}
_REQUIRED = re.compile(
    r"\b(?:required|must have|minimum qualifications|mandatory|requirements)\b",
    re.IGNORECASE,
)
_PREFERRED = re.compile(
    r"\b(?:preferred|bonus|desirable|nice to have|a plus|optional)\b", re.IGNORECASE
)


@dataclass(frozen=True)
class Component:
    matches: tuple[str, ...]
    gaps: tuple[str, ...]
    unknown: tuple[str, ...]

    @property
    def score(self) -> float | None:
        count = len(self.matches) + len(self.gaps)
        return 100 * len(self.matches) / count if count else None


@dataclass(frozen=True)
class Fit:
    score: float | None
    coverage: float
    components: dict[str, Component]
    contributions: dict[str, float]
    version: str = VERSION

    def summary(self) -> str:
        points = "unscored" if self.score is None else f"{self.score:.1f}/100"
        evidence = [m for part in self.components.values() for m in part.matches]
        gaps = sum(len(c.gaps) for c in self.components.values())
        return f"{points} | coverage {self.coverage:.0%} | matches: {', '.join(evidence[:3]) or 'none'} | potential gaps {gaps}"


def _mentions(text: str, terms: tuple[str, ...]) -> dict[str, str]:
    """One literal hit per concept. Short ambiguous language names need case."""
    found = {}
    for name in dict.fromkeys(terms):
        if name in ("go", "r"):
            if re.search(
                r"(?<!\w)" + name.title() + r"(?!\w|\s*&\s*D\b|-to-market)", text
            ):
                found[name] = name.title()
        elif word := match(text, (name, *ALIASES.get(name, ()))):
            found[name] = word
    return found


def _context(body: str, word: str) -> tuple[str, int]:
    """Use nearby wording only. Ambiguous requirement strength stays unspecified."""
    kind = "mentioned"
    level = 0
    for hit in re.finditer(
        r"(?<!\w)" + re.escape(word) + r"(?!\w)", body, re.IGNORECASE
    ):
        before = re.split(r"[.;!?\n]", body[max(0, hit.start() - 75) : hit.start()])[-1]
        after = re.split(r"[.;!?\n]", body[hit.end() : hit.end() + 45])[0]
        local = before + " " + after
        if re.search(
            r"\b(?:not required|no experience required)\b", local, re.IGNORECASE
        ):
            continue
        if _REQUIRED.search(local) and not _PREFERRED.search(local):
            kind = "required"
        elif _PREFERRED.search(local) and kind != "required":
            kind = "preferred"
        for label, rank in LEVEL.items():
            if re.search(
                rf"\b{label}(?: proficiency in| knowledge of)?\s*$",
                before,
                re.IGNORECASE,
            ):
                level = max(level, rank)
    return kind, level


def _component(
    body: str,
    catalog: tuple[str, ...],
    known: tuple[str, ...],
    *,
    skills: dict[str, str] | None = None,
    preferred_only: bool = False,
) -> Component:
    hits = []
    gaps = []
    unknown = []
    for name, word in _mentions(body, catalog + known).items():
        kind, level = _context(body, word)
        label = f"{name} ({kind})"
        if preferred_only and kind != "preferred":
            note = "listed in profile" if name in known else "not verified"
            unknown.append(f"{label}: {note}, outside preferred score")
        elif not known:
            unknown.append(f"{label}: profile section missing")
        elif name not in known:
            gaps.append(f"{label}: not listed in profile")
        elif skills and LEVEL[skills[name]] < level:
            gaps.append(f"{label}: stated proficiency exceeds {skills[name]}")
        else:
            hits.append(label)
    if not hits and not gaps and not unknown:
        unknown.append("No recognized posting criteria")
    return Component(tuple(hits), tuple(gaps), tuple(unknown))


def score(job: JobPosting, categories: dict[str, str], profile: Profile) -> Fit:
    body = job.title + ". " + (job.description or "")
    body = re.sub(r"\bph\.d\.?", "phd", body, flags=re.IGNORECASE)
    role = _component(job.description or "", DUTIES, profile.responsibilities)
    other_role = match(
        job.title,
        (
            "recruiter",
            "product manager",
            "account executive",
            "sales engineer",
            "customer success",
            "community manager",
            "program manager",
            "administrative assistant",
        ),
    )
    if other_role and profile.categories and not categories:
        role = Component(
            role.matches, role.gaps + (f"non-target role: {other_role}",), ()
        )

    if categories and profile.categories:
        role = Component(
            role.matches + tuple(c for c in categories if c in profile.categories),
            role.gaps + tuple(c for c in categories if c not in profile.categories),
            tuple(msg for msg in role.unknown if not msg.startswith("No recognized")),
        )
    parts = {
        "skills": _component(
            body, SKILLS + ("r",), tuple(profile.skills), skills=profile.skills
        ),
        "role": role,
        "experience": _component(body, DOMAINS, profile.experience),
        "qualifications": _component(
            body, QUALIFICATIONS, profile.qualifications, preferred_only=True
        ),
    }
    # A lone unqualified keyword (even repeated) is insufficient evidence.
    criteria = [
        (name, label)
        for name, part in parts.items()
        for label in (*part.matches, *part.gaps)
    ]
    if len({label for _, label in criteria}) == 1 and criteria[0][1].endswith(
        "(mentioned)"
    ):
        for name, label in criteria:
            parts[name] = Component((), (), (f"isolated mention: {label}",))
    active = {
        key: profile.weights[key]
        for key, part in parts.items()
        if part.score is not None and profile.weights[key] > 0
    }
    weight = sum(active.values())
    points = {key: (parts[key].score or 0) * w / weight for key, w in active.items()}
    return Fit(
        round(sum(points.values()), 2) if weight else None,
        weight / sum(profile.weights.values()),
        parts,
        points,
    )


def order(job: JobPosting, fit: Fit) -> tuple[float, str, str, str]:
    return (
        -(fit.score if fit.score is not None else -1),
        job.source,
        job.board_id,
        job.job_id,
    )
