"""Frozen alignment-2 comparison. Run with PYTHONPATH=src under Anaconda."""

import json
import re
from itertools import combinations
from pathlib import Path
from statistics import correlation, mean
from typing import Any

import numpy as np
from threadpoolctl import threadpool_limits

import training_baseline as base
from job_scout.calibration import requirements as employer
from job_scout.calibration.specialist import SKILLS
from job_scout.skills.inventory import LEVELS
from training_features import SPECIAL, level

REF = "3bd40e7929f1d25b92ed7f7597c294afb9b26e04215850796280c792232047e8"
VERSION = "alignment-2"
SPECIALISTS = SPECIAL.union(SKILLS, {"reinforcement learning"})
Row = dict[str, Any]
DEFS = {
    "groups": "Distinct retained qualification groups; AND split, alternatives kept.",
    "mandatory": "Share of decidable mandatory groups with exact rating support.",
    "preferred": "Share of decidable preferred groups with exact rating support.",
    "practical": "Practical presence or explicit depth compatibility across applicable groups.",
    "theoretical": "Theory presence or explicit depth compatibility across applicable groups.",
    "foundational": "Share with basic-only practical evidence.",
    "direct": "Share with exact practical project evidence and working or higher practical rating.",
    "transferable": "Share with exact reviewed transferable project links, never direct credit.",
    "specialist_gaps": "Count of definite mandatory specialist shortfalls, including explicit depth.",
    "absences": "Count of mandatory groups impossible through explicit none alone.",
    "uncertain": "Share with unclear importance or unresolved alternatives.",
    "unverified": "Share with indeterminate rating or scope support.",
}
# Narrower tasks cannot be verified from a general tool name.
NARROW = re.compile(
    r"\bfine[- ]?tun\w*|distributed (?:gpu |model )?training|production[- ]scale|\d+\+? years?|commercial experience|industry experience",
    re.IGNORECASE,
)
RESEARCH = re.compile(
    r"\b(?:research experience|research in|published research|research background|publication record)\b",
    re.IGNORECASE,
)


def links(data: Row) -> dict[str, set[str]]:
    reviewed = {
        (r["record_id"], r["skill"]): r["outcome"]
        for batch in data["reviews"]
        for r in batch
    }
    result = {k: set() for k in ("direct", "transferable", "theory", "research")}
    for (_, skill), kind in reviewed.items():
        if kind in result:
            result[kind].add(skill)
    for finding in data["results"]:
        link = finding["reference"]["link"]
        if (
            finding["status"] == "supported"
            and (link["record_id"], link["skill"]) not in reviewed
        ) and finding["kind"] in ("practical", "tool", "theory"):
            result["theory" if finding["kind"] == "theory" else "direct"].add(
                link["skill"]
            )
    result["research"] = result["direct"] & {
        "computational research",
        "research software",
        "quantitative research",
    }
    return result


def enough(values: list[bool | None], minimum: int) -> bool | None:
    if values.count(True) >= minimum:
        return True
    return False if values.count(False) > len(values) - minimum else None


def assess(
    m: employer.Capability,
    skills: Row,
    evidence: dict[str, set[str]],
    research: bool,
    narrow: bool,
) -> Row:
    key = m.canonical_id or ""
    p, t = (level(skills.get(key, {}), d) for d in ("practical", "theoretical"))
    direct = key in evidence["direct"] and p in ("working", "advanced", "expert")
    transfer = key in evidence["transferable"]

    def supports(value: str | None) -> bool | None:
        if value is None or narrow or m.dimension == "ambiguous":
            return None
        if research and key not in evidence["research"]:
            return None
        return (
            value != "none"
            if not m.threshold
            else LEVELS.index(value) >= LEVELS.index(m.threshold)
        )

    a, b = supports(p), supports(t)
    if m.dimension == "practical":
        b = None
    if m.dimension == "theoretical":
        a = None
    # Unspecified mode: a split decision cannot prove either adequacy or absence.
    ok = (
        a
        if m.dimension == "practical"
        else b
        if m.dimension == "theoretical"
        else a
        if a == b
        else None
    )
    none = (
        p == "none"
        if m.dimension == "practical"
        else t == "none"
        if m.dimension == "theoretical"
        else p == t == "none"
    )
    return {
        "practical": a,
        "theoretical": b,
        "ok": ok,
        "absent": ok is False and none,
        "direct": direct and a is True,
        "transferable": transfer,
        "foundational": p == "basic" if p else None,
        "specialist": m.name in SPECIALISTS,
    }


def groups(
    body: str, req: Row, skills: Row, evidence: dict[str, set[str]]
) -> list[Row]:
    seen = set()
    rows = []
    for g in employer.interpret(body, source="review").groups:
        if g.negated or g.example or "employer context" in g.uncertainty:
            continue
        # Bind a parenthetical to its own term, never the next item.
        importance = g.importance
        tail = body[g.members[-1].mention.end : g.clause.end]
        if re.match(r"\s*\((?:not required|not necessary)\)", tail, re.IGNORECASE):
            continue
        if re.match(r"\s*\((?:preferred|beneficial|optional)\)", tail, re.IGNORECASE):
            importance = "preferred"
        elif re.match(r"\s*\((?:mandatory|required)\)", tail, re.IGNORECASE):
            importance = "mandatory"
        elif (
            g.cue
            and g.cue.text.lower() == "requires"
            and not re.search(
                r"\b(?:role|position|job|work|candidate)\s+$",
                body[g.clause.start : g.cue.start],
                re.IGNORECASE,
            )
        ):
            importance = "uncertain"
        unresolved = (
            g.operator == "unresolved"
            or "open or unresolved alternatives" in g.uncertainty
        )
        if importance == "uncertain" and not any(
            m.canonical_id in req for m in g.members
        ):
            continue
        units = [(m,) for m in g.members] if g.operator == "AND" else [g.members]
        for unit in units:
            names = tuple(m.name for m in unit)
            prefix = body[g.clause.start : unit[0].mention.start]
            # Fields of study and publication venues are not independent skill demands.
            if re.search(
                r"\b(?:degree|bachelor|master|ph\.?d|b\.s\.|m\.s\.|publications? in)\b[^;.!?]{0,145}$",
                prefix,
                re.IGNORECASE,
            ):
                continue
            research = bool(RESEARCH.search(g.clause.text))
            narrow = bool(NARROW.search(g.clause.text))
            minimum = 1 if g.operator == "AND" else g.minimum or 1
            signature = (
                importance,
                minimum,
                unresolved,
                research,
                narrow,
                tuple((m.name, m.dimension, m.threshold) for m in unit),
            )
            if signature in seen:
                continue
            seen.add(signature)
            members = [assess(m, skills, evidence, research, narrow) for m in unit]
            row: Row = {
                "names": names,
                "kind": importance,
                "span": [g.clause.start, g.clause.end],
                "research": research,
                "narrow": narrow,
                "minimum": minimum,
                "specialist": all(v["specialist"] for v in members),
                "depth": [m.threshold for m in unit],
                "mode": [m.dimension for m in unit],
            }
            for field in (
                "ok",
                "practical",
                "theoretical",
                "direct",
                "transferable",
                "foundational",
            ):
                row[field] = (
                    None if unresolved else enough([v[field] for v in members], minimum)
                )
            row["absent"] = (
                not unresolved and sum(not v["absent"] for v in members) < minimum
            )
            rows.append(row)
    return rows


def extract(
    body: str, req: Row, skills: Row, evidence: dict[str, set[str]]
) -> tuple[Row, list[Row]]:
    rows = groups(body, req, skills, evidence)
    v: Row = dict.fromkeys(DEFS)
    v["groups"] = len(rows)
    if not rows:
        return v, rows
    for field in (
        "mandatory",
        "preferred",
        "practical",
        "theoretical",
        "foundational",
        "direct",
        "transferable",
    ):
        kind = field in ("mandatory", "preferred")
        vals = [
            r["ok" if kind else field] for r in rows if not kind or r["kind"] == field
        ]
        known = [int(a) for a in vals if a is not None]
        if known:
            v[field] = mean(known)
    mandatory = [r for r in rows if r["kind"] == "mandatory" and r["ok"] is not None]
    special = [r for r in mandatory if r["specialist"]]
    if mandatory:
        v["absences"] = sum(r["absent"] for r in mandatory)
    if special:
        v["specialist_gaps"] = sum(not r["ok"] for r in special)
    v["uncertain"] = mean(int(r["kind"] == "uncertain") for r in rows)
    v["unverified"] = mean(int(r["ok"] is None) for r in rows)
    return v, rows


def quality(matrix: list[Row], audit: list[list[Row]]) -> Row:
    missing = {k: sum(v[k] is None for v in matrix) for k in DEFS}
    counts = {
        kind: sum(any(r["kind"] == kind for r in rows) for rows in audit)
        for kind in ("mandatory", "preferred")
    }
    pairs = []
    for a, b in combinations(DEFS, 2):
        xy = [(r[a], r[b]) for r in matrix if r[a] is not None and r[b] is not None]
        if len(xy) > 1:
            x, y = zip(*xy, strict=True)
            if len(set(x)) > 1 and len(set(y)) > 1:
                pairs.append([a, b, len(x), correlation(x, y)])
    return {
        "missing": missing,
        "identified": counts,
        "correlations": pairs,
        "positive": {k: sum(bool(v[k]) for v in matrix) for k in DEFS},
    }


def run() -> str:
    jobs, _, _ = base.load()
    d, _ = base.frozen("technical-1", base.DATA)

    def verified(name: str, h: str) -> bytes:
        raw = (base.ROOT / name).read_bytes()
        if base.digest(raw) != h:
            raise ValueError("Snapshot mismatch")
        return raw

    def published(suffix: str) -> bytes:
        (name,) = [n for n in d["sources"] if n.endswith(suffix)]
        return verified(name, d["sources"][name])

    support = links(json.loads(published("/results.json")))
    snapshot = verified(
        "training/technical-1/" + base.DATA[:16] + "/skills.jsonl",
        d["sha256"]["skills.jsonl"],
    )
    skills = {s["id"]: s for s in map(json.loads, snapshot.splitlines())}
    if len(skills) != 267:
        raise ValueError("Skills drift")
    prefix = "training/logistic-1/" + REF[:16] + "/"
    cfg = json.loads(verified(prefix + "manifest.json", REF))
    if cfg["config"] != base.CONFIG or cfg["script"] != base.digest(
        Path(base.__file__).read_bytes()
    ):
        raise ValueError("Baseline drift")
    old = {n: json.loads(verified(prefix + n, h)) for n, h in cfg["sha256"].items()}
    scores = []
    for j, r in zip(jobs, old["rows.json"], strict=True):
        if any(
            j[k] != r[k]
            for k in ("job", "rating", "group", "description_group", "employer_group")
        ):
            raise ValueError("Identity drift")
        scores.append(r["score"])
    matrix, audit = map(
        list,
        zip(
            *(
                extract(j["description"], j["requirements"], skills, support)
                for j in jobs
            ),
            strict=True,
        ),
    )
    x = np.array([list(v.values()) for v in matrix], dtype=float)
    with threadpool_limits(limits=1):
        results = base.evaluate(jobs, x, list(DEFS), scores, cfg["fit_cut"])
    for strategy, res in results.items():
        if res["fold"] != old["results.json"][strategy]["fold"]:
            raise ValueError("Fold mismatch")

    def encode(obj: Any) -> bytes:
        return json.dumps(obj, sort_keys=True, allow_nan=False, indent=2).encode()

    files = {
        "matrix.json": encode(matrix),
        "groups.json": encode(audit),
        "results.json": encode(results),
    }
    files["manifest.json"] = encode(
        {
            "version": VERSION,
            "dataset": base.DATA,
            "baseline": REF,
            "columns": list(DEFS),
            "definitions": DEFS,
            "jobs": [j["job"] for j in jobs],
            "quality": quality(matrix, audit),
            "script": base.digest(Path(__file__).read_bytes()),
            "sha256": {k: base.digest(v) for k, v in files.items()},
        }
    )
    out = base.ROOT / "training" / VERSION / base.digest(files["manifest.json"])[:16]
    out.mkdir(mode=0o700, parents=True, exist_ok=True)
    for name, data in files.items():
        path = out / name
        if path.exists():
            if path.read_bytes() != data:
                raise ValueError("Artifact drift")
        else:
            with path.open("xb") as stream:
                stream.write(data)
    return str(out)


if __name__ == "__main__":
    print(run())
