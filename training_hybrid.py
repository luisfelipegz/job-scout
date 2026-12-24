"""Private ranking replay only. No discovery, lead mutations or neural training."""

import json
import math
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import numpy as np
from threadpoolctl import threadpool_limits

import training_baseline as base
import training_neural as nn

NETWORK = "daf3b08d35fc20bd447ba24ecd27ce2560fecad7817552d0085a6d3584ad6a4c"
Row = dict[str, Any]


def checked(path: Path, h: str) -> Row:
    data = path.read_bytes()
    if base.digest(data) != h:
        raise ValueError("Unexpected artifact")
    return json.loads(data)


def selection(path: Path, rows: list[Row], expected: str) -> None:
    if Path(str(path) + "-wal").exists() or base.digest(path.read_bytes()) != expected:
        raise ValueError("Requires the Phase 4 database snapshot")
    with closing(
        sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)
    ) as db:
        for row in rows:
            queue, raw = db.execute(
                "SELECT queue,assessment FROM jobs WHERE id=?", (row["job"],)
            ).fetchone()
            a = json.loads(raw)
            if row["comparison"] == "matched" and (
                a["fit"]["version"] != "fit-v3" or a["fit"]["score"] != row["score"]
            ):
                raise ValueError("Stored assessment changed")
            row.update(queue=queue, priority=a["priority"]["value"])
            row["selected"] = (
                row["comparison"] == "matched"
                and queue in ("priority", "review")
                and row["priority"] is not None
            )


def logistic(
    rows: list[Row], x: np.ndarray, f: np.ndarray, reference: Row
) -> np.ndarray:
    y = base.targets(rows, False)
    p = np.zeros((len(rows), 4))
    for fold in range(5):
        test = f == fold
        model = base.pipeline().fit(x[~test], y[~test])
        p[test] = model.predict_proba(x[test])
    if p.argmax(axis=1).tolist() != reference["four"]["predictions"]["logistic"]:
        raise ValueError("Logistic replay diverged")
    return p


def order(rows: list[Row], method: str, queues: bool) -> list[Row]:
    return sorted(
        rows,
        key=lambda r: (
            queues and r["queue"] != "priority",
            -r[method],
            -r["fit"] if method == "priority" else 0,
            r["job"],
        ),
    )


def metrics(ranked: list[Row], reference: list[Row], k: int) -> Row:
    if (
        sorted(r["job"] for r in ranked) != sorted(r["job"] for r in reference)
        or len(ranked) < k
    ):
        raise ValueError("Candidate pool changed or too small")

    def dcg(grades: list[int]) -> float:
        return sum((2**g - 1) / math.log2(i + 2) for i, g in enumerate(grades[:k]))

    grades = [r["rating"] for r in ranked]
    ideal = dcg(sorted(grades, reverse=True))
    top = ranked[:k]
    old = {r["job"] for r in reference[:k]}
    current = {r["job"] for r in top}
    return {
        "precision": sum(g >= 2 for g in grades[:k]) / k,
        "ndcg": dcg(grades) / ideal if ideal else None,
        "relevant_retained": sum(g >= 2 for g in grades),
        "relevant_top": sum(g >= 2 for g in grades[:k]),
        "irrelevant": [r["job"] for r in top if r["rating"] == 0],
        "weak": [r["job"] for r in top if r["rating"] == 1],
        "promoted_zero": [
            r["job"] for r in top if r["rating"] == 0 and r["job"] not in old
        ],
        "specialist_fp": [r["job"] for r in top if r["rating"] < 2 and r["gap"]],
        "demoted": [
            r["job"]
            for r in reference[:k]
            if r["rating"] >= 2 and r["job"] not in current
        ],
        "promoted": [r["job"] for r in top if r["rating"] >= 2 and r["job"] not in old],
    }


def compare(pool: list[Row], queues: bool) -> Row:
    if len({r["group"] for r in pool}) != len(pool):
        raise ValueError("Duplicate canonical identity")
    ref = order(pool, "fit", queues)
    result = {}
    for method in ("fit", "logistic", "neural", "hybrid", "priority"):
        sorted_rows = order(pool, method, queues)
        result[method] = {
            "order": [r["job"] for r in sorted_rows],
            **{str(k): metrics(sorted_rows, ref, k) for k in (10, 20)},
        }
    return result


def build() -> Path:
    cfg, old = nn.read("logistic-1", nn.BASELINE)
    features, files = nn.read("alignment-2", nn.FEATURE)
    folder = base.ROOT / "training/mlp-1" / NETWORK[:16]
    manifest = checked(folder / "manifest.json", NETWORK)
    neural = checked(folder / "results.json", manifest["results_sha256"])
    rows = old["rows.json"]
    ids = [r["job"] for r in rows]
    if (
        manifest["features"] != nn.FEATURE
        or features["baseline"] != nn.BASELINE
        or ids != features["jobs"]
        or ids != manifest["jobs"]
        or cfg["config"] != base.CONFIG
        or base.digest(Path(base.__file__).read_bytes()) != cfg["script"]
    ):
        raise ValueError("Snapshot mismatch")
    selection(base.ROOT / "job-scout.sqlite3", rows, cfg["database"])
    x = nn.matrix(files["matrix.json"], features["columns"])
    results: Row = {}
    for scheme in ("grouped", "employer"):
        folds = nn.checked_folds(rows, scheme, old["results.json"], neural)
        nn.checked_folds(rows, scheme, neural, files["results.json"])
        with threadpool_limits(limits=1):
            probs = logistic(rows, x, folds, files["results.json"][scheme])
        net = neural[scheme]["four"][str(manifest["primary"])]["probabilities"]
        records = []
        for r, l, p, v, f in zip(
            rows, probs, net, files["matrix.json"], folds, strict=True
        ):
            fit = r["score"] / 100 if r["score"] is not None else None
            s = p[3] + 0.5 * p[2]
            records.append(
                dict(
                    r,
                    fold=int(f),
                    fit=fit,
                    neural=s,
                    logistic=float(l[3] + 0.5 * l[2]),
                    hybrid=(fit + s) / 2 if fit is not None else None,
                    gap=bool(v["specialist_gaps"]),
                )
            )
        pool = [r for r in records if r["selected"]]
        results[scheme] = {
            "records": records,
            "pooled": compare(pool, False),
            "queues": compare(pool, True),
        }

    def encode(data: Row) -> bytes:
        return json.dumps(data, sort_keys=True, allow_nan=False, indent=2).encode()

    raw = encode(results)
    meta = encode(
        {
            "version": "hybrid-1",
            "network": NETWORK,
            "baseline": nn.BASELINE,
            "features": nn.FEATURE,
            "formula": "(fit/100 + P3 + 0.5*P2)/2",
            "tie": "ascending job ID",
            "gain": "2^grade - 1",
            "script": base.digest(Path(__file__).read_bytes()),
            "results": base.digest(raw),
        }
    )
    out = base.ROOT / "training/hybrid-1" / base.digest(meta)[:16]
    out.mkdir(mode=0o700, parents=True, exist_ok=True)
    for name, data in (("manifest.json", meta), ("results.json", raw)):
        path = out / name
        if path.exists():
            if path.read_bytes() != data:
                raise ValueError("Result drift")
        else:
            with path.open("xb") as stream:
                stream.write(data)
    return out


if __name__ == "__main__":
    print(build())
