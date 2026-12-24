"""One fixed retrospective logistic experiment. Run with PYTHONPATH=src."""

import hashlib
import json
import random
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from typing import Any

import numpy as np
import sklearn
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import confusion_matrix, precision_recall_fscore_support
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from threadpoolctl import threadpool_limits

from job_scout.priority import load_policy

ROOT = Path(__file__).resolve().parent / "private"
DATA = "251973ee43646571976954f96e1debc2c8e6ee9903f2795dfebf644efb1101fa"
FEATURE = "b2a5bab9d23577e92f791387fde69d54f16324a0ef0d703a22169e4fd87caa64"
CONFIG = {
    "seed": 20261224,
    "folds": 5,
    "C": 1.0,
    "solver": "lbfgs",
    "max_iter": 2000,
    "tol": 1e-8,
}
Row = dict[str, Any]


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def frozen(version: str, ref: str) -> tuple[Row, dict[str, bytes]]:
    folder = ROOT / "training" / version / ref[:16]
    raw = (folder / "manifest.json").read_bytes()
    if digest(raw) != ref:
        raise ValueError("Unexpected manifest")
    m = json.loads(raw)
    files = {}
    for name, h in m["sha256"].items():
        content = (folder / name).read_bytes()
        if digest(content) != h:
            raise ValueError("Frozen file changed")
        if name in ("examples.jsonl", "index.json", "labels.json", "matrix.json"):
            files[name] = content
    return m, files


def load() -> tuple[list[Row], np.ndarray, list[str]]:
    d, raw = frozen("technical-1", DATA)
    m, x = frozen("alignment-1", FEATURE)
    jobs = [json.loads(line) for line in raw["examples.jsonl"].splitlines()]
    if m["dataset"] != DATA or m["inputs"] != d["sha256"]:
        raise ValueError("Mismatched dataset")
    for j, i, l in zip(
        jobs, json.loads(x["index.json"]), json.loads(x["labels.json"]), strict=True
    ):
        if any(j[k] != v for k, v in i.items()) or l != {
            "job": j["job"],
            "rating": j["rating"],
        }:
            raise ValueError("Misaligned examples")
    matrix = np.array(json.loads(x["matrix.json"]), dtype=float)
    if matrix.shape != (len(jobs), len(m["columns"])) or matrix.shape != (97, 11):
        raise ValueError("Unexpected matrix dimensions")
    return jobs, matrix, m["columns"]


def targets(jobs: list[Row], binary: bool) -> np.ndarray:
    y = np.array([j["rating"] for j in jobs])
    return (y >= 2).astype(int) if binary else y


def folds(jobs: list[Row], employer: bool) -> np.ndarray:
    """Union all overlapping keys before balancing sizes, independent of labels."""
    group = list(range(len(jobs)))
    keys = ["group", "description_group"] + (["employer_group"] if employer else [])
    for key in keys:
        seen: dict[Any, int] = {}
        for i, j in enumerate(jobs):
            a, b = group[i], group[seen.setdefault(j[key], i)]
            if a != b:
                group = [b if v == a else v for v in group]
    blocks = sorted(set(group))
    random.Random(CONFIG["seed"]).shuffle(blocks)
    sizes = [0] * CONFIG["folds"]
    assignment = {}
    for b in sorted(blocks, key=group.count, reverse=True):
        k = sizes.index(min(sizes))
        sizes[k] += group.count(b)
        assignment[b] = k
    if min(sizes) == 0:
        raise ValueError("Too few independent groups")
    return np.array([assignment[b] for b in group])


def pipeline() -> Any:
    return make_pipeline(
        SimpleImputer(strategy="median", add_indicator=True, keep_empty_features=True),
        StandardScaler(),
        LogisticRegression(
            **{k: CONFIG[k] for k in ("C", "solver", "max_iter", "tol")},
            random_state=CONFIG["seed"],
        ),
    )


def metrics(y: np.ndarray, p: np.ndarray, k: int) -> Row:
    labels = list(range(k))
    precision, recall, f1, support = precision_recall_fscore_support(
        y, p, labels=labels, zero_division=0
    )
    return {
        "n": len(y),
        "balanced_accuracy": float(recall[support > 0].mean()),
        "macro_f1": float(f1.mean()),
        "precision": precision.tolist(),
        "recall": recall.tolist(),
        "support": support.tolist(),
        "matrix": confusion_matrix(y, p, labels=labels).tolist(),
    }


def report(y: np.ndarray, p: np.ndarray, f: np.ndarray, k: int) -> Row:
    parts = [metrics(y[f == i], p[f == i], k) for i in range(CONFIG["folds"])]
    return {
        **metrics(y, p, k),
        "folds": parts,
        "fold_sd": {
            name: float(np.std([r[name] for r in parts]))
            for name in ("balanced_accuracy", "macro_f1")
        },
    }


def compare(jobs: list[Row], path: Path) -> tuple[list[float | None], list[str]]:
    scores: list[float | None] = []
    reasons = []
    with closing(
        sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)
    ) as db:
        for j in jobs:
            posting, assessment = db.execute(
                "SELECT posting,assessment FROM jobs WHERE id=?", (j["job"],)
            ).fetchone()
            p = json.loads(posting)
            fit = json.loads(assessment)["fit"] or {}
            reason = "matched"
            if (p["company"], p["title"], p["description"]) != (
                j["employer"],
                j["title"],
                j["description"],
            ):
                reason = "snapshot mismatch"
            elif fit.get("version") != "fit-v3" or fit.get("score") is None:
                reason = "unscored"
            scores.append(fit["score"] if reason == "matched" else None)
            reasons.append(reason)
    return scores, reasons


def evaluate(
    jobs: list[Row],
    x: np.ndarray,
    names: list[str],
    scores: list[float | None],
    cut: float,
) -> Row:
    result: Row = {}
    s = np.array(scores, dtype=float)
    match = np.isfinite(s)
    for employer in (False, True):
        f = folds(jobs, employer)
        run: Row = {"fold": f.tolist()}
        for binary in (False, True):
            k = 2 if binary else 4
            y = targets(jobs, binary)
            pred = {key: np.zeros_like(y) for key in ("majority", "logistic")}
            coefficients = []
            for i in range(CONFIG["folds"]):
                test = f == i
                train = ~test
                if len(set(y[train])) != k:
                    raise ValueError("Missing training class")
                pred["majority"][test] = np.bincount(y[train]).argmax()
                model = pipeline().fit(x[train], y[train])
                if max(model[-1].n_iter_) >= CONFIG["max_iter"]:
                    raise ValueError("Convergence failed")
                pred["logistic"][test] = model.predict(x[test])
                coefficients.append(
                    dict(
                        zip(
                            model[0].get_feature_names_out(names).tolist(),
                            model[-1].coef_.T.tolist(),
                            strict=True,
                        )
                    )
                )
            task: Row = {
                "metrics": {key: report(y, p, f, k) for key, p in pred.items()},
                "predictions": {key: p.tolist() for key, p in pred.items()},
                "coefficients": coefficients,
            }
            if binary:
                task["matched"] = {
                    key: report(y[match], p[match], f[match], k)
                    for key, p in {**pred, "fit-v3": (s >= cut).astype(int)}.items()
                }
            run["binary" if binary else "four"] = task
        result["employer" if employer else "grouped"] = run
    return result


def build() -> Path:
    jobs, x, names = load()
    db = ROOT / "job-scout.sqlite3"
    if Path(str(db) + "-wal").exists():
        raise ValueError("Require checkpointed database")
    db_hash = digest(db.read_bytes())
    policy = load_policy(ROOT / "priority.toml")
    scores, reasons = compare(jobs, db)
    if digest(db.read_bytes()) != db_hash:
        raise ValueError("Source drift")
    with threadpool_limits(limits=1):
        results = evaluate(jobs, x, names, scores, policy.relevant_score)
    rows = [
        {
            **{
                k: j[k]
                for k in (
                    "job",
                    "group",
                    "description_group",
                    "employer_group",
                    "rating",
                )
            },
            "score": s,
            "comparison": r,
            "fit_prediction": int(s >= policy.relevant_score)
            if s is not None
            else None,
        }
        for j, s, r in zip(jobs, scores, reasons, strict=True)
    ]
    manifest = {
        "version": "logistic-1",
        "technical-1": DATA,
        "alignment-1": FEATURE,
        "database": db_hash,
        "script": digest(Path(__file__).read_bytes()),
        "columns": names,
        "config": CONFIG,
        "preprocessing": "fold median, train missing indicators, standardized; L2, no class weights",
        "binary": "grade >= 2",
        "fit_cut": policy.relevant_score,
        "strong": policy.strong_score,
        "python": sys.version,
        "sklearn": sklearn.__version__,
        "numpy": np.__version__,
    }

    def encode(obj: Any) -> bytes:
        return json.dumps(obj, sort_keys=True, allow_nan=False, indent=2).encode()

    files = {"results.json": encode(results), "rows.json": encode(rows)}
    manifest["sha256"] = {n: digest(v) for n, v in files.items()}
    files["manifest.json"] = encode(manifest)
    target = ROOT / "training/logistic-1" / digest(files["manifest.json"])[:16]
    target.mkdir(parents=True, mode=0o700, exist_ok=True)
    for n, v in files.items():
        path = target / n
        if path.exists():
            if path.read_bytes() != v:
                raise ValueError("Output drift")
        else:
            with path.open("xb") as stream:
                stream.write(v)
    return target


if __name__ == "__main__":
    print(build())
