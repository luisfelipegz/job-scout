"""Read frozen Phase 4A outputs and separate human judgments. Offline only."""

import csv
import hashlib
import json
import re
from ast import literal_eval
from collections import Counter
from pathlib import Path

from job_scout.posting_identity import role

ROOT = Path("private/phase4a")
DEST = ROOT / "calibration"
Row = dict[str, str]
HOLD = "Evidence required"
GAP = "no target category matched"
TITLE = "excluded title phrase matched"
QUANT = re.compile(
    r"\b(?:quant(?:itative)? (?:risk |finance )?(?:research\w*|analyst|trader|developer)|systematic (?:research\w*|trading)|quantitative finance)\b",
    re.IGNORECASE,
)
TECH = re.compile(
    r"\b(?:industrial scientist|scientific (?:research\w*|computing)|research (?:analyst|engineer|scientist)|data (?:engineering|analytics developer|strategy)|graduate (?:trader|trading)|automation engineer)\b",
    re.IGNORECASE,
)


def strategy_e(row: Row) -> str:
    """Only allow specific soft gates to enter evidence collection."""
    reasons = set(literal_eval(row["reasons"]))
    if not reasons or reasons - {GAP, TITLE, "geography"} or row["guard"]:
        return "Excluded"
    if TITLE in reasons and row["phrase"] not in {"intern", "internship"}:
        return "Excluded"
    if "geography" in reasons and row["geography"] != "no: Non-US work location":
        return "Excluded"
    if row["D"] in (HOLD, "duplicate role"):
        return HOLD
    title = row["title"]
    if re.search(
        r"\b(?:principal|lead|director|manager|clinical|equity research|postdoc\w*)\b",
        title,
        re.IGNORECASE,
    ):
        return "Excluded"
    if QUANT.search(title) or TECH.search(title):
        return HOLD
    return "Excluded"


def pair(row: Row) -> tuple[str, str]:
    key = role(row["employer"], row["title"])
    if not key:
        raise ValueError("Incomplete identity")
    return key


def write(name: str, rows: list[Row]) -> None:
    with (DEST / name).open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


def main() -> None:
    data = json.loads((DEST / "judgments.json").read_text())

    def read(name: str) -> list[Row]:
        raw = (ROOT / name).read_bytes()
        if hashlib.sha256(raw).hexdigest() != data["sha256"][name]:
            raise ValueError("Frozen input changed")
        return list(csv.DictReader(raw.decode().splitlines(keepends=True)))

    rows = read("exclusions.csv")
    sample = read("sample.csv")
    labels = data["judgments"]
    reviewed = []
    for s in sample:
        (row,) = [r for r in rows if s.items() <= r.items()]
        reviewed.append(row)
    if [r["identity"] for r in reviewed] != list(labels):
        raise ValueError("Sample mismatch")
    seen = set()
    for r in rows:
        r["E"] = strategy_e(r)
        if r["E"] == HOLD:
            if pair(r) in seen:
                r["E"] = "duplicate role"
            seen.add(pair(r))
    write("all.csv", rows)
    write(
        "comparison.csv",
        [dict(r, judgment=data["scale"][labels[r["identity"]]]) for r in reviewed],
    )
    for k in "ABCDE":
        print(
            k,
            Counter((labels[r["identity"]], r[k]) for r in reviewed),
            Counter(r[k] for r in rows),
        )
    # Purposeful, role-disjoint contrasts. Keep output blind to strategy.
    used = {pair(r) for r in reviewed}
    # Avoid ambiguous joins when the blind fields describe multiple postings.
    used.update(key for key, count in Counter(map(pair, rows)).items() if count > 1)
    ordered = sorted(
        rows, key=lambda r: hashlib.sha256(r["identity"].encode()).digest()
    )
    second = []
    for d, e, n in [(False, True, 6), (True, True, 6), (False, False, 6)]:
        for r in ordered:
            if (
                pair(r) in used
                or r["guard"]
                or (r["D"] == HOLD) != d
                or (r["E"] == HOLD) != e
                or "duplicate role" in (r["D"], r["E"])
            ):
                continue
            used.add(pair(r))
            second.append(r)
            n -= 1
            if not n:
                break
    second.sort(
        key=lambda r: hashlib.sha256(("blind" + r["identity"]).encode()).digest()
    )
    write("sample2.csv", [{k: r[k] for k in sample[0]} for r in second])
    write("sample2_key.csv", [{"identity": r["identity"]} for r in second])


if __name__ == "__main__":
    main()
