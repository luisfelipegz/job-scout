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


def load_companies(path: Path) -> list[Company]:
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
        if not isinstance(board, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", board):
            raise ConfigError(f"Invalid board_id in company #{i}.")
        if not isinstance(provider, str) or provider not in (
            "greenhouse",
            "lever",
            "ashby",
        ):
            raise ConfigError(f"Invalid provider in company #{i}.")
        if not isinstance(enabled, bool):
            raise ConfigError(f"Invalid enabled flag in company #{i}.")
        if (provider, board) in seen:
            raise ConfigError(f"Duplicate board in company #{i}.")
        seen.add((provider, board))
        if enabled:
            companies.append(Company(name.strip(), board, provider))
    if not companies:
        raise ConfigError("Enable at least one company.")
    return companies
