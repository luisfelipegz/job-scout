"""Private, optional search rules. Never include preference values in errors."""

import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from job_scout.config import ConfigError

CATEGORIES = (
    "quantitative_research",
    "machine_learning",
    "data_science",
    "research_engineering",
)
LEVELS = (
    "intern",
    "junior",
    "mid",
    "senior",
    "staff",
    "principal",
    "lead",
    "manager",
    "director",
)


@dataclass(frozen=True)
class Constraints:
    needs_sponsorship: bool = False
    has_work_authorization: bool | None = None
    experience_years: int | None = None
    seniority: tuple[str, ...] = ()
    locations: tuple[str, ...] = ()
    workplaces: tuple[str, ...] = ()
    required_phrases: tuple[str, ...] = ()


@dataclass(frozen=True)
class Search:
    categories: tuple[str, ...] = ()
    include: tuple[str, ...] = ()
    exclude: tuple[str, ...] = ()
    exclude_titles: tuple[str, ...] = ()
    exclude_student_only: bool = False
    exclude_unknown: bool = False
    synonyms: dict[str, tuple[str, ...]] = field(default_factory=dict)
    constraints: Constraints = Constraints()
    exclude_institutional_postdocs: bool = False
    academic_employers: tuple[str, ...] = ()
    national_labs: tuple[str, ...] = ()
    industry_employers: tuple[str, ...] = ()


def read_table(
    data: dict[str, object], name: str, allowed: tuple[str, ...]
) -> dict[str, object]:
    table = data.get(name, {})
    if not isinstance(table, dict) or table.keys() - set(allowed):
        raise ConfigError(f"Invalid table or unknown field in [{name}].")
    return table


def terms(
    table: dict[str, object], name: str, allowed: tuple[str, ...] = ()
) -> tuple[str, ...]:
    values = table.get(name, [])
    if not isinstance(values, list) or any(
        not isinstance(v, str) or not v.strip() or not v.isprintable() for v in values
    ):
        raise ConfigError(f"Expected a list of nonempty phrases for {name}.")
    result = tuple(dict.fromkeys(v.strip().lower() for v in values))
    if allowed and set(result) - set(allowed):
        raise ConfigError(f"Unsupported value in {name}.")
    return result


def load_search(path: Path) -> Search:
    try:
        with path.open("rb") as file:
            data = tomllib.load(file)
    except (OSError, ValueError):
        raise ConfigError("Cannot read search TOML.") from None
    if not data or data.keys() - {"search", "eligibility", "synonyms"}:
        raise ConfigError("Expected search, eligibility or synonyms tables.")
    rules = read_table(
        data,
        "search",
        (
            "categories",
            "include",
            "exclude",
            "exclude_titles",
            "exclude_student_only",
            "exclude_unknown",
            "exclude_institutional_postdocs",
            "academic_employers",
            "national_labs",
            "industry_employers",
        ),
    )
    options = read_table(data, "eligibility", tuple(Constraints.__dataclass_fields__))
    synonyms = read_table(data, "synonyms", CATEGORIES)
    years = options.get("experience_years")
    if years is not None and (type(years) is not int or years < 0):
        raise ConfigError("Invalid experience_years.")
    postdocs = rules.get("exclude_institutional_postdocs", False)
    academic = terms(rules, "academic_employers")
    labs = terms(rules, "national_labs")
    industry = terms(rules, "industry_employers")
    if len(set(academic + labs + industry)) != len(academic + labs + industry):
        raise ConfigError("Conflicting employer types in search preferences.")
    students = rules.get("exclude_student_only", False)
    skip = rules.get("exclude_unknown", False)
    needs = options.get("needs_sponsorship", False)
    auth = options.get("has_work_authorization")
    if (
        not isinstance(postdocs, bool)
        or not isinstance(students, bool)
        or not isinstance(skip, bool)
        or not isinstance(needs, bool)
        or (auth is not None and not isinstance(auth, bool))
    ):
        raise ConfigError("Expected boolean eligibility and exclusion flags.")
    return Search(
        categories=terms(rules, "categories", CATEGORIES),
        include=terms(rules, "include"),
        exclude=terms(rules, "exclude"),
        exclude_titles=terms(rules, "exclude_titles"),
        exclude_student_only=students,
        exclude_unknown=skip,
        exclude_institutional_postdocs=postdocs,
        academic_employers=academic,
        national_labs=labs,
        industry_employers=industry,
        synonyms={key: terms(synonyms, key) for key in synonyms},
        constraints=Constraints(
            needs_sponsorship=needs,
            has_work_authorization=auth,
            experience_years=years,
            seniority=terms(options, "seniority", LEVELS),
            locations=terms(options, "locations"),
            workplaces=terms(options, "workplaces", ("remote", "hybrid", "on-site")),
            required_phrases=terms(options, "required_phrases"),
        ),
    )
