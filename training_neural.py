"""Fixed offline MLP experiment. No database access or deployable model selection."""

import json
import sys
import warnings
from pathlib import Path
from typing import Any

import numpy as np
import scipy
import sklearn
from scipy.stats import spearmanr
from sklearn.exceptions import ConvergenceWarning
from sklearn.impute import SimpleImputer
from sklearn.neural_network import MLPClassifier
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from threadpoolctl import threadpool_limits

import training_baseline as base

FEATURE = "f1d6505c42fd36aa9ccf3d6def65d4f5b70395b89f960237355d55095be4413f"
BASELINE = "3bd40e7929f1d25b92ed7f7597c294afb9b26e04215850796280c792232047e8"
SEEDS = (20261224, 20261225, 20261226)
PARAMS = {
    "hidden_layer_sizes": (4,),
    "activation": "tanh",
    "solver": "lbfgs",
    "alpha": 3.0,
    "max_iter": 1000,
    "max_fun": 15000,
    "tol": 1e-6,
    "early_stopping": False,
}
Row = dict[str, Any]


def read(version: str, ref: str) -> tuple[Row, Row]:
    folder = base.ROOT / "training" / version / ref[:16]
    raw = (folder / "manifest.json").read_bytes()
    if base.digest(raw) != ref:
        raise ValueError("Unrecognized manifest")
    manifest = json.loads(raw)
    files = {}
    for name, h in manifest["sha256"].items():
        data = (folder / name).read_bytes()
        if base.digest(data) != h:
            raise ValueError("Input mismatch")
        if name != "groups.json":
            files[name] = json.loads(data)
    return manifest, files


def matrix(rows: list[Row], columns: list[str]) -> np.ndarray:
    if len(set(columns)) != 12 or any(set(row) != set(columns) for row in rows):
        raise ValueError("Feature schema mismatch")
    return np.array([[r[k] for k in columns] for r in rows], dtype=float)


def checked_folds(rows: list[Row], scheme: str, old: Row, new: Row) -> np.ndarray:
    f = np.array(old[scheme]["fold"])
    if f.tolist() != new[scheme]["fold"] or set(f) != set(range(5)):
        raise ValueError("Different validation folds")
    keys = ["group", "description_group"]
    if scheme == "employer":
        keys.append("employer_group")
    for key in keys:
        values = [j[key] for j in rows]
        if len(set(zip(values, f, strict=True))) != len(set(values)):
            raise ValueError("Group leakage")
    return f


def predict(model: Row, x: np.ndarray) -> np.ndarray:
    """Replay private JSON weights without unpickling executable objects."""
    z = (np.where(np.isnan(x), model["median"], x) - model["mean"]) / model["scale"]
    w, b = model["weights"], model["bias"]
    logits = np.tanh(z @ w[0] + b[0]) @ w[1] + b[1]
    if logits.shape[1] == 1:
        logits = np.column_stack((np.zeros(len(x)), logits))
    exp = np.exp(logits - logits.max(axis=1, keepdims=True))
    return exp / exp.sum(axis=1, keepdims=True)


def fit(x: np.ndarray, y: np.ndarray, seed: int) -> Row:
    model = make_pipeline(
        SimpleImputer(strategy="median", keep_empty_features=True),
        StandardScaler(),
        MLPClassifier(**PARAMS, random_state=seed),
    )
    with warnings.catch_warnings():
        warnings.simplefilter("error", ConvergenceWarning)
        model.fit(x, y)
    imp, scale, net = model.steps[0][1], model.steps[1][1], model.steps[2][1]
    saved = {
        "median": imp.statistics_.tolist(),
        "mean": scale.mean_.tolist(),
        "scale": scale.scale_.tolist(),
        "weights": [a.tolist() for a in net.coefs_],
        "bias": [a.tolist() for a in net.intercepts_],
        "classes": net.classes_.tolist(),
        "iterations": int(net.n_iter_),
    }
    np.testing.assert_allclose(predict(saved, x), model.predict_proba(x), atol=1e-12)
    return saved


def ranking(y: np.ndarray, probs: np.ndarray) -> Row:
    score = probs[:, 3] + 0.5 * probs[:, 2]
    top = np.argsort(-score, kind="stable")[:10]
    return {
        "score": score.tolist(),
        "spearman": float(spearmanr(y, score).statistic),
        "grade_means": [float(score[y == g].mean()) for g in range(4)],
        "top10_counts": np.bincount(y[top], minlength=4).tolist(),
    }


def experiment(
    x: np.ndarray, y: np.ndarray, f: np.ndarray, seed: int, matched: np.ndarray
) -> Row:
    k = len(set(y))
    probabilities = np.zeros((len(y), k))
    train = []
    models = []
    for fold in range(5):
        test = f == fold
        saved = fit(x[~test], y[~test], seed)
        if saved["classes"] != list(range(k)):
            raise ValueError("Missing training class")
        train.append(base.metrics(y[~test], predict(saved, x[~test]).argmax(axis=1), k))
        probabilities[test] = predict(saved, x[test])
        models.append(saved)
    p = probabilities.argmax(axis=1)
    result = {
        "train": train,
        "models": models,
        "probabilities": probabilities.tolist(),
        "prediction": p.tolist(),
        "metrics": base.report(y, p, f, k),
    }
    if k == 2:
        result["matched"] = base.report(y[matched], p[matched], f[matched], k)
    else:
        result["ranking"] = ranking(y, probabilities)
    return result


def build() -> Path:
    m, features = read("alignment-2", FEATURE)
    cfg, old = read("logistic-1", BASELINE)
    rows = old["rows.json"]
    if (
        m["baseline"] != BASELINE
        or m["dataset"] != cfg["technical-1"]
        or m["jobs"] != [r["job"] for r in rows]
    ):
        raise ValueError("Input alignment failed")
    x = matrix(features["matrix.json"], m["columns"])
    if x.shape != (97, 12) or any(r["rating"] not in range(4) for r in rows):
        raise ValueError("Unexpected dataset")
    matched = np.array([r["comparison"] == "matched" for r in rows])
    results: Row = {}
    with threadpool_limits(limits=1):
        for scheme in ("grouped", "employer"):
            ref = features["results.json"]
            f = checked_folds(rows, scheme, old["results.json"], ref)
            run: Row = {"fold": f.tolist()}
            for task in ("four", "binary"):
                y = base.targets(rows, task == "binary")
                previous = ref[scheme][task]
                task_results: Row = {"reference": previous["metrics"]}
                if task == "binary":
                    task_results["matched_reference"] = previous["matched"]
                for seed in SEEDS:
                    task_results[str(seed)] = experiment(x, y, f, seed, matched)
                run[task] = task_results
            results[scheme] = run

    def encode(obj: Any) -> bytes:
        return json.dumps(obj, sort_keys=True, allow_nan=False).encode()

    data = encode(results)
    manifest = encode(
        {
            "version": "mlp-1",
            "jobs": m["jobs"],
            "columns": m["columns"],
            "features": FEATURE,
            "baseline": BASELINE,
            "primary": SEEDS[0],
            "sensitivity": SEEDS[1:],
            "params": PARAMS,
            "preprocessing": "fold median; empty column zero; training standardization",
            "python": sys.version,
            "numpy": np.__version__,
            "sklearn": sklearn.__version__,
            "scipy": scipy.__version__,
            "scripts": {
                p.name: base.digest(p.read_bytes())
                for p in (Path(__file__), Path(base.__file__))
            },
            "results_sha256": base.digest(data),
        }
    )
    out = base.ROOT / "training/mlp-1" / base.digest(manifest)[:16]
    out.mkdir(mode=0o700, parents=True, exist_ok=True)
    for name, content in (("results.json", data), ("manifest.json", manifest)):
        path = out / name
        if path.exists():
            if path.read_bytes() != content:
                raise ValueError("Result drift")
        else:
            with path.open("xb") as stream:
                stream.write(content)
    return out


if __name__ == "__main__":
    print(build())
