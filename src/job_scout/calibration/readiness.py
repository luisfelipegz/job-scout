"""Fixed ranking references for later, explicitly labeled decisions only."""

import math
import sqlite3
from collections import Counter
from itertools import groupby
from pathlib import Path

from . import passive
from .passive import Event


def performance(rows: list[Event], field: str) -> str:
    """Pairwise accuracy and expected binary nDCG, averaging over tied ranks."""
    if {e.label for e in rows} != {0, 1}:
        return "unavailable (need both classes)"

    def score(e: Event) -> float:
        if field == "constant":
            return 0.0
        value = e.snapshot["baselines"][field]
        return -1.0 if value is None else float(value)

    positives = sum(e.label == 1 for e in rows)
    negatives = len(rows) - positives
    higher = wins = 0.0
    dcg = 0.0
    rank = 0
    for _, bucket in groupby(sorted(rows, key=score, reverse=True), key=score):
        ties = list(bucket)
        good = sum(x.label == 1 for x in ties)
        bad = len(ties) - good
        wins += (higher + good / 2) * bad
        higher += good
        dcg += (
            good
            / len(ties)
            * sum(1 / math.log2(i + 2) for i in range(rank, min(10, rank + len(ties))))
        )
        rank += len(ties)
    ideal = sum(1 / math.log2(i + 2) for i in range(min(10, positives)))
    return f"pair accuracy {wins / (positives * negatives):.3f} | nDCG@10 {dcg / ideal:.3f}"


def checks(train: list[Event], test: list[Event]) -> list[str]:
    """Conservative pilot guardrails, not statistical guarantees."""
    blockers = []
    for name, rows, minimum, per_class in (
        ("train", train, 100, 25),
        ("test", test, 30, 10),
    ):
        labels = Counter(e.label for e in rows)
        employers = Counter(e.employer for e in rows)
        if len(rows) < minimum or min(labels[0], labels[1]) < per_class:
            blockers.append(f"{name} needs {minimum} groups and {per_class} per class")
        if len({e.snapshot.get("queue") for e in rows}) < 2:
            blockers.append(f"{name} needs feedback outside a single queue")
        if len(employers) < 5 or max(employers.values(), default=0) > 0.3 * len(rows):
            blockers.append(f"{name} needs 5 employers and at most 30% per employer")
    if len({e.at[:10] for e in train}) < 10:
        blockers.append("need 10 training days")
    return blockers


def describe(events: list[Event], boundary: str | None) -> str:
    lines = [
        "Passive feedback | offline only | no model trained",
        f"Events {len(events)} | groups {len({e.group for e in events})} | later holdout starts {boundary or 'pending'}",
        f"Quality before exclusions {dict(Counter(e.quality for e in events))}",
        f"Excluded {dict(Counter(e.exclusion for e in events if e.exclusion))}",
    ]
    for target in ("technical", "preference"):
        rows = [e for e in events if e.target == target and e.split != "excluded"]
        train = [e for e in rows if e.split == "train"]
        test = [e for e in rows if e.split == "test"]
        lines.append(f"\n{target} | usable {len(rows)}")
        for name, pool in (("train", train), ("test", test)):
            employers = Counter(e.employer for e in pool)
            positives = sum(e.label == 1 for e in pool)
            lines.append(
                f"{name} {len(pool)} | positive {positives} | negative {len(pool) - positives} | employers {len(employers)} | largest share {max(employers.values(), default=0) / max(1, len(pool)):.1%} | queues {dict(Counter(e.snapshot['queue'] for e in pool))}"
            )
        reasons = checks(train, test)
        lines.append(
            "Blocked — " + ", ".join(reasons)
            if reasons
            else "Minimum sample checks passed. Review exposure bias before any experiment."
        )
        fields = ["constant", "skill_count", "fit"]
        if target == "preference":
            fields.append("priority")
        for field in fields:
            lines.append(field + " | " + performance(test, field))
    return "\n".join(lines)


def build(db: sqlite3.Connection) -> str:
    events = passive.collect(db)
    boundary = passive.partition(events)
    report = describe(events, boundary)
    passive.save(Path("private/passive"), events, report)
    return report
