"""Ordinal diagnostics for a fixed pool. No probability or recall estimates."""

import math
import statistics
from collections import Counter
from dataclasses import dataclass
from typing import Any

from job_scout.discovery import AREAS


@dataclass(frozen=True)
class Point:
    key: int
    grade: int
    score: float
    areas: tuple[str, ...] = ()


def ranks(values: list[float]) -> list[float]:
    counts = Counter(values)
    result = {}
    i = 1
    for v, n in sorted(counts.items()):
        result[v] = i + (n - 1) / 2
        i += n
    return [result[v] for v in values]


def spearman(rows: list[Point]) -> float | None:
    x = ranks([r.score for r in rows])
    y = ranks([r.grade for r in rows])
    if len(set(x)) < 2 or len(set(y)) < 2:
        return None
    return statistics.correlation(x, y)


def ndcg(grades: list[int], k: int) -> float | None:
    def gain(values: list[int]) -> float:
        return math.fsum(
            (2**v - 1) / math.log2(i + 2) for i, v in enumerate(values[:k])
        )

    ideal = gain(sorted(grades, reverse=True))
    return gain(grades) / ideal if ideal else None


def measure(rows: list[Point]) -> dict[str, Any]:
    ordered = sorted(rows, key=lambda r: (-r.score, r.key))
    grades = [r.grade for r in ordered]
    result: dict[str, Any] = {
        "n": len(rows),
        "order": [r.key for r in ordered],
        "rho": spearman(rows),
    }
    for k in (5, 10):
        result[f"p{k}"] = grades[:k].count(3) / len(grades[:k]) if grades else None
    for k in (5, 10, 30):
        result[f"ndcg{k}"] = ndcg(grades, k)
    for k in (5, 10, 20):
        result[f"weak{k}"] = grades[:k].count(1)
    result["by_grade"] = {}
    for grade in range(4):
        values = sorted(r.score for r in ordered if r.grade == grade)
        result["by_grade"][str(grade)] = {
            "n": len(values),
            "values": values,
            "mean": statistics.mean(values) if values else None,
            "median": statistics.median(values) if values else None,
        }
    result["coverage"] = {}
    for area in [*AREAS, "untagged"]:

        def member(r: Point, name: str = area) -> bool:
            return name in r.areas if r.areas else name == "untagged"

        result["coverage"][area] = {
            "n": sum(member(r) for r in rows),
            "relevant": sum(member(r) and r.grade >= 2 for r in rows),
            "strong": sum(member(r) and r.grade == 3 for r in rows),
            "top10_relevant": sum(member(r) and r.grade >= 2 for r in ordered[:10]),
            "top10_strong": sum(member(r) and r.grade == 3 for r in ordered[:10]),
        }
    return result
