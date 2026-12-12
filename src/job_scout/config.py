"""Read a single company without exposing private values in errors."""

import re
import tomllib
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Company:
    name: str
    board_id: str


def load_company(path: Path) -> Company:
    try:
        with path.open("rb") as file:
            section = tomllib.load(file).get("company")
    except (OSError, ValueError):
        raise ValueError("Cannot read configuration or parse TOML.") from None
    if section is None or not isinstance(section, dict):
        raise ValueError("Expected a [company] table.")
    if section.get("provider") != "greenhouse":
        raise ValueError("Expected company.provider to be greenhouse.")
    name, board = section.get("name"), section.get("board_id")
    if not isinstance(name, str) or not name.strip() or not name.isprintable():
        raise ValueError("Invalid company.name.")
    if not isinstance(board, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", board):
        raise ValueError("Invalid company.board_id.")
    return Company(name.strip(), board)
