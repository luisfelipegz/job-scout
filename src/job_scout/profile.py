"""Parse a technical profile separately from mandatory eligibility settings."""

import tomllib
from dataclasses import dataclass, replace
from pathlib import Path

from job_scout.config import ConfigError
from job_scout.preferences import CATEGORIES, LEVELS, Search, read_table, terms

DEFAULT_WEIGHTS = {
    "skills": 40.0,
    "role": 25.0,
    "experience": 20.0,
    "qualifications": 15.0,
}
LEVEL = {"basic": 1, "working": 2, "advanced": 3, "expert": 4}


@dataclass(frozen=True)
class Profile:
    skills: dict[str, str]
    categories: tuple[str, ...]
    responsibilities: tuple[str, ...]
    experience: tuple[str, ...]
    qualifications: tuple[str, ...]
    weights: dict[str, float]
    minimum_score: float
    experience_years: int | None
    seniority: tuple[str, ...]

    def search(self, base: Search) -> Search:
        """Resolve hard criteria outside the scorer. Explicit search overrides win."""
        c = base.constraints
        return replace(
            base,
            constraints=replace(
                c,
                experience_years=self.experience_years
                if c.experience_years is None
                else c.experience_years,
                seniority=c.seniority or self.seniority,
            ),
        )


def _number(value: object) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (float, int))
        or not 0 <= value <= 100
    ):
        raise ConfigError("Weights and minimum_score must be numbers from 0 to 100.")
    return float(value)


def load_profile(path: Path) -> Profile:
    try:
        with path.open("rb") as file:
            data = tomllib.load(file)
    except (OSError, ValueError):
        raise ConfigError("Cannot read profile TOML.") from None
    if data.keys() - {
        "skills",
        "background",
        "preferences",
        "weights",
        "ranking",
        "eligibility",
    }:
        raise ConfigError("Unexpected profile section.")
    skills = {}
    raw = data.get("skills", {})
    if not isinstance(raw, dict):
        raise ConfigError("Expected a skills table.")
    for key, value in raw.items():
        name = key.lower().strip()
        if (
            not name
            or not name.isprintable()
            or name in skills
            or not isinstance(value, str)
            or value not in LEVEL
        ):
            raise ConfigError(
                "Use unique skills and basic, working, advanced or expert proficiency."
            )
        skills[name] = value
    fields = ("research", "computing", "professional", "projects")
    background = read_table(data, "background", (*fields, "qualifications"))
    experience = tuple(
        dict.fromkeys(t for key in fields for t in terms(background, key))
    )
    prefs = read_table(data, "preferences", ("categories", "responsibilities"))
    ranking = read_table(data, "ranking", ("minimum_score",))
    overrides = read_table(data, "weights", tuple(DEFAULT_WEIGHTS))
    weights = {k: _number(overrides.get(k, w)) for k, w in DEFAULT_WEIGHTS.items()}
    if not sum(weights.values()):
        raise ConfigError("At least one weight must be positive.")
    constraints = read_table(data, "eligibility", ("experience_years", "seniority"))
    years = constraints.get("experience_years")
    if years is not None and (type(years) is not int or years < 0):
        raise ConfigError("Invalid experience_years.")
    profile = Profile(
        skills,
        terms(prefs, "categories", CATEGORIES),
        terms(prefs, "responsibilities"),
        experience,
        terms(background, "qualifications"),
        weights,
        _number(ranking.get("minimum_score", 0)),
        years,
        terms(constraints, "seniority", LEVELS),
    )
    if not any(
        (
            skills,
            profile.categories,
            profile.responsibilities,
            experience,
            profile.qualifications,
        )
    ):
        raise ConfigError("Provide at least one technical criterion.")
    return profile
