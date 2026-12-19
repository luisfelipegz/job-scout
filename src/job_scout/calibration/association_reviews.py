"""Private, append-only human decisions on exact experience and competency pairs."""

import argparse
import hashlib
import json
from collections import Counter
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Literal, get_args

from . import associations
from .experience_cli import _private, _publish

VERSION = "association-reviews-1"
ROOT = associations.ROOT.parent / VERSION
Outcome = Literal["direct", "transferable", "restricted", "rejected"]
Pair = tuple[str, str]


@dataclass(frozen=True)
class Decision:
    record_id: str
    skill: str
    outcome: Outcome
    contribution: str
    limitation: str
    # User wording for reconciliation only. Never an effective inventory rating.
    proficiency_statement: str | None = None

    @property
    def pair(self) -> Pair:
        return self.record_id, self.skill


@dataclass(frozen=True)
class Reviews:
    library: associations.Library
    history: tuple[tuple[Decision, ...], ...]

    def current(self) -> dict[Pair, Decision]:
        return {d.pair: d for batch in self.history for d in batch}

    def counts(self) -> Counter[str]:
        current = self.current()
        counts: Counter[str] = Counter()
        for link in self.library.links:
            decision = current.get((link.record_id, link.skill))
            counts[decision.outcome if decision else link.status] += 1
        return counts

    def report(self) -> str:
        lines = [
            "# Association decisions",
            f"{VERSION} · {len(self.history)} revisions",
            "Only direct decisions support the stated activity directly. Restricted and transferable decisions retain their limits. Rejections apply only to the named association. User proficiency statements do not change inventory levels.",
            " · ".join(f"{k} {v}" for k, v in sorted(self.counts().items())),
        ]
        links = {(x.record_id, x.skill): x for x in self.library.links}
        for key, d in self.current().items():
            link = links[key]
            lines.extend(
                [
                    f"## {d.skill} — {d.outcome}",
                    f"{d.record_id} · {link.source}[{link.start}:{link.end}]",
                    "> " + link.quote,
                    "**User contribution** — " + d.contribution,
                    "**Scope limit** — " + d.limitation,
                ]
            )
            if d.proficiency_statement:
                lines.append("**Separate user statement** — " + d.proficiency_statement)
        return "\n\n".join(lines) + "\n"


def validate(lib: associations.Library, batch: tuple[Decision, ...]) -> None:
    targets = {
        (x.record_id, x.skill): x.kind for x in lib.links if x.status == "proposed"
    }
    if not batch or len({d.pair for d in batch}) != len(batch):
        raise ValueError("Empty batch or duplicate association")
    for d in batch:
        fields = [d.contribution, d.limitation]
        if d.proficiency_statement is not None:
            fields.append(d.proficiency_statement)
        if (
            d.pair not in targets
            or d.outcome not in get_args(Outcome)
            or not all(isinstance(s, str) and s.strip() for s in fields)
        ):
            raise ValueError("Invalid decision or unknown proposal")
        if targets[d.pair] == "transferable" and d.outcome == "direct":
            raise ValueError("Transferable evidence cannot be promoted to direct")


def _digest(lib: associations.Library) -> str:
    return hashlib.sha256(json.dumps(asdict(lib), sort_keys=True).encode()).hexdigest()


def read() -> Reviews:
    lib = associations.read_library()
    history = []
    if ROOT.exists():
        _private(ROOT)
        digest = _digest(lib)
        for i, path in enumerate(sorted(ROOT.glob("review-*.json")), 1):
            _private(path)
            event = json.loads(path.read_bytes())
            if (
                path.name != f"review-{i:06}.json"
                or event["version"] != VERSION
                or event["revision"] != i
                or event["origin"] != "user"
                or event["library_sha256"] != digest
                or not datetime.fromisoformat(event["recorded_at"]).tzinfo
            ):
                raise ValueError("Stale or invalid association review")
            batch = tuple(Decision(**item) for item in event["decisions"])
            validate(lib, batch)
            history.append(batch)
    return Reviews(lib, tuple(history))


def append(batch: tuple[Decision, ...], *, expected_revision: int) -> None:
    reviews = read()
    if len(reviews.history) != expected_revision:
        raise ValueError("Stale revision")
    validate(reviews.library, batch)
    ROOT.mkdir(mode=0o700, exist_ok=True)
    revision = expected_revision + 1
    _publish(
        ROOT / f"review-{revision:06}.json",
        {
            "version": VERSION,
            "revision": revision,
            "origin": "user",
            "recorded_at": datetime.now(UTC).isoformat(),
            "library_sha256": _digest(reviews.library),
            "decisions": [asdict(d) for d in batch],
        },
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["verify", "report"])
    args = parser.parse_args(argv)
    try:
        reviews = read()
        if args.command == "verify":
            print(len(reviews.history), "revisions", dict(reviews.counts()))
        else:
            print(reviews.report(), end="")
    except (ValueError, TypeError, KeyError, OSError, AttributeError):
        print("Review verification failed. Check the original library and revisions.")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
