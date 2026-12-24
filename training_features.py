"""Offline technical features from the approved technical-1 files only."""

import hashlib
import json
import statistics as stats
from collections import Counter
from itertools import combinations
from pathlib import Path
from typing import Any

from job_scout.calibration.requirements import interpret
from job_scout.refinement import SPECIALISTS
from job_scout.skills.inventory import LEVELS

ROOT = Path(__file__).resolve().parent / "private/training"
SOURCE = "251973ee43646571976954f96e1debc2c8e6ee9903f2795dfebf644efb1101fa"
VERSION = "alignment-1"
DIMENSIONS = ("practical", "theoretical")
KINDS = ("required", "preferred", "requested")
SPECIAL = frozenset(term for family in SPECIALISTS for term in family)
DEFINITIONS = {
    "terms": "Distinct structured skill terms, including ambiguous requests.",
    "uncertain_share": "Fraction with less than high extraction confidence.",
    "known_share": "Fraction of skill dimensions with confirmed, known levels.",
    **{
        f"{kind}_{dim}": f"Fraction of known {kind} {dim} ratings above explicit none. Skill presence only."
        for kind in KINDS
        for dim in DIMENSIONS
    },
    "mandatory_absences": "Distinct definite mandatory skills with explicit absence in applicable dimensions.",
    "specialist_absences": "Subset of mandatory absences exactly named in Legacy specialist vocabulary.",
}
Row = dict[str, Any]
Vector = dict[str, float | None]


def level(skill: Row, dimension: str) -> str | None:
    value = skill.get(dimension)
    return (
        value
        if skill.get(dimension + "_confirmed") is True
        and value in LEVELS
        and value != "unknown"
        else None
    )


def compute(body: str, requirements: dict[str, Row], skills: dict[str, Row]) -> Vector:
    """No job metadata, decisions or labels cross this boundary."""
    vector: Vector = dict.fromkeys(DEFINITIONS)
    vector["terms"] = len(requirements)
    if not requirements:
        return vector
    vector["uncertain_share"] = stats.mean(
        int(r["confidence"] != "high") for r in requirements.values()
    )
    known = 0
    for kind in KINDS:
        for dim in DIMENSIONS:
            levels = [
                level(skills.get(k, {}), dim)
                for k, r in requirements.items()
                if r["kind"] == kind
            ]
            observed = [v for v in levels if v is not None]
            known += len(observed)
            if observed:
                vector[f"{kind}_{dim}"] = stats.mean(int(v != "none") for v in observed)
    vector["known_share"] = known / (2 * len(requirements))

    assessed: set[str] = set()
    absent: set[str] = set()
    for g in interpret(body, source="snapshot").groups:
        if (
            g.importance != "mandatory"
            or g.operator != "AND"
            or g.example
            or g.negated
            or set(g.uncertainty) - {"threshold unspecified for one or more terms"}
        ):
            continue
        for member in g.members:
            k = member.canonical_id
            if (
                not k
                or requirements.get(k, {}).get("kind") != "required"
                or member.dimension == "ambiguous"
            ):
                continue
            dims = (
                DIMENSIONS if member.dimension == "unspecified" else (member.dimension,)
            )
            evidence = [level(skills.get(k, {}), dim) for dim in dims]
            if None in evidence:
                continue
            assessed.add(k)
            if all(v == "none" for v in evidence):
                absent.add(k)
    if assessed:
        vector["mandatory_absences"] = len(absent)
    if assessed & SPECIAL:
        vector["specialist_absences"] = len(absent & SPECIAL)
    return vector


def quality(vectors: list[Vector]) -> Row:
    summary: Row = {}
    correlations = []
    for name in DEFINITIONS:
        values = sorted(v for r in vectors if (v := r[name]) is not None)
        summary[name] = {
            "missing": len(vectors) - len(values),
            "distinct": len(set(values)),
        }
        if values:
            summary[name].update(
                min=values[0],
                median=stats.median(values),
                max=values[-1],
                modal_share=Counter(values).most_common(1)[0][1] / len(values),
            )
    for a, b in combinations(DEFINITIONS, 2):
        pairs = [
            (x, y)
            for r in vectors
            if (x := r[a]) is not None and (y := r[b]) is not None
        ]
        if len(pairs) >= 2:
            xs, ys = zip(*pairs, strict=True)
            if len(set(xs)) > 1 and len(set(ys)) > 1:
                correlations.append(
                    dict_pair(a, b, len(pairs), stats.correlation(xs, ys))
                )
    return {
        "distribution": summary,
        "pearson": correlations,
        "no_terms": sum(r["terms"] == 0 for r in vectors),
        "only_requested": sum(
            r["requested_practical"] is not None
            and r["required_practical"] is None
            and r["preferred_practical"] is None
            for r in vectors
        ),
    }


def dict_pair(a: str, b: str, n: int, r: float) -> Row:
    return {"pair": [a, b], "n": n, "r": round(r, 6)}


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def generate(root: Path = ROOT, source: str = SOURCE) -> Path:
    folder = root / "technical-1" / source[:16]
    raw = (folder / "manifest.json").read_bytes()
    if sha(raw) != source:
        raise ValueError("Dataset manifest mismatch")
    manifest = json.loads(raw)

    def read(name: str) -> list[Row]:
        content = (folder / name).read_bytes()
        if sha(content) != manifest["sha256"][name]:
            raise ValueError("Input checksum mismatch")
        return [json.loads(line) for line in content.splitlines()]

    jobs = read("examples.jsonl")
    snapshot = read("skills.jsonl")
    skills = {s["id"]: s for s in snapshot}
    if (
        len(skills) != len(snapshot)
        or len(skills) != manifest["skills"]
        or len(jobs) != manifest["counts"]["examples"]
        or len({j["group"] for j in jobs}) != len(jobs)
        or any(j["rating"] not in range(4) for j in jobs)
    ):
        raise ValueError("Invalid example or skill identities")
    vectors = [compute(j["description"], j["requirements"], skills) for j in jobs]
    fields = (
        "job",
        "group",
        "description_group",
        "employer_group",
        "review_date",
        "source",
        "key",
        "text_source",
        "rubric",
    )
    files = {
        "matrix.json": [list(r.values()) for r in vectors],
        "missing.json": [[v is None for v in r.values()] for r in vectors],
        "index.json": [{k: j[k] for k in fields} for j in jobs],
        "labels.json": [{"job": j["job"], "rating": j["rating"]} for j in jobs],
    }

    def encode(obj: Any) -> bytes:
        return (json.dumps(obj, sort_keys=True, allow_nan=False) + "\n").encode()

    outputs = {name: encode(value) for name, value in files.items()}
    outputs["manifest.json"] = encode(
        {
            "version": VERSION,
            "dataset": source,
            "inputs": manifest["sha256"],
            "columns": list(DEFINITIONS),
            "definitions": DEFINITIONS,
            "shape": [len(jobs), len(DEFINITIONS)],
            "quality": quality(vectors),
            "sha256": {k: sha(v) for k, v in outputs.items()},
        }
    )
    target = root / VERSION / sha(outputs["manifest.json"])[:16]
    target.mkdir(parents=True, mode=0o700, exist_ok=True)
    for name, data in outputs.items():
        path = target / name
        if path.exists():
            if path.read_bytes() != data:
                raise ValueError("Artifact mismatch")
        else:
            with path.open("xb") as stream:
                stream.write(data)
    return target


if __name__ == "__main__":
    print(generate())
