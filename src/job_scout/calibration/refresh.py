"""Read-only refresh diagnostics. No production scoring or tracker writes."""

import math
import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass

from job_scout.calibration.metrics import Point, ndcg
from job_scout.locations import Geography, _options, _place, _state


def places(location: str, policy: Geography) -> set[tuple[str, str]]:
    """Report explicit US choices individually, without a city allowlist."""
    result = set()
    for part in _options(re.sub(r"\s+\d{5}(?:-\d{4})?\b", "", location)):
        status, _, _ = _place(part, policy)
        if status != "yes":
            continue
        fields = part.split(",")
        state = _state(fields[-1].strip()) if len(fields) > 1 else None
        city = fields[0].strip()
        if not state:
            codes = {
                code
                for group in (policy.preferred, policy.less_preferred)
                for code, names in group.items()
                if city.casefold() in names
            }
            if len(codes) == 1:
                state = codes.pop()
        result.add((city, state or "unspecified"))
    return result


def grades(rows: Iterable[Point]) -> dict[str, float | None]:
    """Each key must represent one independent group. Unscored rows go last."""
    pool = sorted(rows, key=lambda p: (-p.score, p.key))
    if len({p.key for p in pool}) != len(pool) or any(
        p.grade not in range(4) for p in pool
    ):
        raise ValueError("Duplicate key or invalid grade")
    y = [p.grade for p in pool]
    high = [p.grade for p in pool if p.score >= 70]
    negatives = sum(v < 2 for v in y)
    return {
        "P@10": sum(v >= 2 for v in y[:10]) / 10 if len(y) >= 10 else None,
        "P@20": sum(v >= 2 for v in y[:20]) / 20 if len(y) >= 20 else None,
        "nDCG@10": ndcg(y, 10),
        "grade 3 @10": y[:10].count(3) / 10 if len(y) >= 10 else None,
        "weak among high": sum(v < 2 for v in high) / len(high) if high else None,
        "high among weak": sum(v < 2 for v in high) / negatives if negatives else None,
    }


def unique_labels(rows: Iterable[tuple[str, int]]) -> dict[str, int]:
    """Deduplicate a single review batch. Conflicting judgments require resolution."""
    result: dict[str, int] = {}
    for key, y in rows:
        if (
            not key.strip()
            or type(y) is not int
            or y not in range(4)
            or result.setdefault(key, y) != y
        ):
            raise ValueError("Invalid or conflicting review")
    return result


@dataclass(frozen=True)
class DemandSignal:
    kind: str
    fit: float
    target: bool


def study_score(
    rows: Iterable[DemandSignal], practical: str, hours: int
) -> float | None:
    """Relative review heuristic. Unknown proficiency deliberately skips scoring."""
    severity = {
        "none": 1.0,
        "basic": 0.8,
        "working": 0.45,
        "advanced": 0.15,
        "expert": 0.05,
    }
    if hours <= 0:
        raise ValueError("Expected positive hours")
    if practical not in severity:
        return None
    importance = {"required": 1.0, "preferred": 0.5, "requested": 0.35, "context": 0.0}
    counts = Counter[float]()
    for r in rows:
        counts[importance[r.kind] * (1 + int(r.target)) * (0.5 + r.fit / 200)] += 1
    demand = sum(w * n for w, n in counts.items())
    return round(100 * math.log1p(demand) * severity[practical] / math.sqrt(hours), 2)


def related_title(left: str, right: str) -> bool:
    """Diagnostic hold only. Do not use title similarity to link submissions."""

    def words(title: str) -> set[str]:
        return set(re.findall(r"[a-z0-9+#]+", title.casefold()))

    a, b = words(left), words(right)
    return min(len(a), len(b)) >= 3 and (a <= b or b <= a)


def qualification_review(text: str) -> list[str]:
    """Return explicit signals for offline review. Never claim a missing skill."""
    patterns = {
        "onboard deployment": r"\d+\+? years of deploying machine learning systems onboard",
        "live trading record": r"(?:proven|documented|established|demonstrated) (?:track )?record of (?:profitable|positive p&l) (?:live |proprietary )?trading",
        "gpu runtime": r"(?:must have|required:?) (?:experience )?(?:building|developing) (?:gpu|cuda) runtimes?",
        "code generation": r"(?:must have|required:?) experience (?:in|with) (?:llm code generation|reinforcement learning for code)",
        "supplier management": r"(?:must have|required:?) (?:experience )?(?:in |with )?(?:procurement|vendor management)",
    }
    flags = []
    for clause in re.split(r"[.;\n]", text.casefold()):
        if re.search(r"\b(no|not|or|preferred|optional|bonus|plus|ideally)\b", clause):
            continue
        for label, pattern in patterns.items():
            if re.search(pattern, clause) and label not in flags:
                flags.append(label)
    return flags
