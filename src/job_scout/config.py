"""Validate all boards before contacting any provider."""

import re
import tomllib
from dataclasses import dataclass
from pathlib import Path


class ConfigError(ValueError):
    """Invalid board settings safe to report to the user."""


@dataclass(frozen=True)
class Company:
    name: str
    board_id: str
    provider: str = "greenhouse"
    aliases: tuple[str, ...] = ()
    areas: tuple[str, ...] = ()
    # Operational input only. Keep following previously selected postings after title edits.
    tracked_ids: frozenset[str] = frozenset()
    focused: bool = False


def load_companies(path: Path) -> list[Company]:
    from job_scout.discovery import AREAS

    try:
        with path.open("rb") as file:
            data = tomllib.load(file)
    except (OSError, ValueError):
        raise ConfigError("Cannot read configuration or parse TOML.") from None
    if set(data) == {"company"}:
        rows = [data["company"]]
    elif set(data) == {"companies"} and isinstance(data["companies"], list):
        rows = data["companies"]
    else:
        raise ConfigError("Expected [[companies]] or one legacy [company].")
    companies = []
    seen = set()
    for i, row in enumerate(rows, 1):
        if not isinstance(row, dict) or row.keys() - {
            "name",
            "board_id",
            "provider",
            "enabled",
            "focused",
            "aliases",
            "areas",
        }:
            raise ConfigError(f"Invalid company table #{i}.")
        name, board, provider = (
            row.get("name"),
            row.get("board_id"),
            row.get("provider"),
        )
        enabled = row.get("enabled", True)
        if not isinstance(name, str) or not name.strip() or not name.isprintable():
            raise ConfigError(f"Invalid name in company #{i}.")
        # Ashby also hosts domain-style board identifiers. Keep each segment nonempty.
        pattern = r"[A-Za-z0-9_-]+"
        if provider == "ashby":
            pattern += r"(?:\.[A-Za-z0-9_-]+)*"
        if not isinstance(board, str) or not re.fullmatch(pattern, board):
            raise ConfigError(f"Invalid board_id in company #{i}.")
        if not isinstance(provider, str) or provider not in (
            "greenhouse",
            "lever",
            "ashby",
            "smartrecruiters",
            "workable",
            "recruitee",
        ):
            raise ConfigError(f"Invalid provider in company #{i}.")
        if not isinstance(enabled, bool) or not isinstance(
            row.get("focused", False), bool
        ):
            raise ConfigError(f"Invalid enabled flag in company #{i}.")
        identity = board.casefold() if provider == "smartrecruiters" else board
        if (provider, identity) in seen:
            raise ConfigError(f"Duplicate board in company #{i}.")
        seen.add((provider, identity))
        aliases = row.get("aliases", [])
        areas = row.get("areas", [])
        if not isinstance(aliases, list) or not all(
            isinstance(v, str) and v.strip() and v.isprintable() for v in aliases
        ):
            raise ConfigError(f"Invalid aliases in company #{i}.")
        if not isinstance(areas, list) or not all(
            isinstance(v, str) and v in AREAS for v in areas
        ):
            raise ConfigError(f"Invalid discovery areas in company #{i}.")
        if enabled:
            companies.append(
                Company(
                    name.strip(),
                    board,
                    provider,
                    tuple(a.strip() for a in aliases),
                    tuple(areas),
                    focused=row.get("focused", False),
                )
            )
    if not companies:
        raise ConfigError("Enable at least one company.")
    return companies
