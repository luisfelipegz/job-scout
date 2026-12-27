"""Explicit private training and promotion commands, executed in the ML environment."""

import fcntl
import json
import os
import sqlite3
import sys
import tempfile
from collections import defaultdict
from contextlib import closing
from pathlib import Path
from typing import Any

import numpy as np
import sklearn
from threadpoolctl import threadpool_limits

import training_baseline as base
import training_final as final
import training_neural as nn
import training_qualifications as qa
import web_shadow as shadow
from job_scout import registry, storage
from job_scout.skills.market import quality
from skill_bank import LEVELS
from training_hybrid import NETWORK, checked

Row = dict[str, Any]
# Web has no distinct "irrelevant" choice. Skip is a weak-fit proxy only.
MAPPING = {"3/3 Strong Fit": 3, "2/3 Worth Reviewing": 2, "1/3 Skip": 1}


def fingerprint(obj: Any) -> str:
    return base.digest(final.encode(obj))


def collect(
    history: list[Row], blocked: set[int], legacy: Path, leads: Path
) -> tuple[list[Row], list[Row]]:
    """Read explicit ratings across all dispositions. Never expose notes as features."""
    entries: dict[int, list[Row]] = defaultdict(list)
    excluded = []
    local: dict[tuple[str, ...], int] = {}
    with (
        closing(sqlite3.connect(legacy.as_uri() + "?mode=ro", uri=True)) as db,
        closing(sqlite3.connect(leads.as_uri() + "?mode=ro", uri=True)) as web,
    ):
        db.row_factory = sqlite3.Row
        groups, _ = registry.link(db, persist=False)
        blocked = {groups.get(i, i) for i in blocked}
        for j in history:
            entries[groups[j["job"]]].append(j)
        for key, raw in web.execute("SELECT job_id,fields FROM leads ORDER BY job_id"):
            row = json.loads(raw)
            label = row.get("Fit rating")
            if not label and not row.get("Feedback / Rejection Reason"):
                continue
            event = {"job": key, "raw": label, "source": "web"}
            if (
                not isinstance(label, str)
                or label not in MAPPING
                or str(key) != row.get("Job Scout ID")
            ):
                excluded.append(
                    event | {"reason": "invalid or missing rating/identity"}
                )
                continue
            if row.get("Enrichment confidence", "confirmed") != "confirmed":
                excluded.append(event | {"reason": "unconfirmed employer association"})
                continue
            if row.get("Evaluation") == "preliminary":
                excluded.append(event | {"reason": "preliminary evaluation"})
                continue
            group = groups.get(key, key)
            body = row.get("Original description") or ""
            if key > 0:
                stored = db.execute(
                    "SELECT posting FROM jobs WHERE id=?", (key,)
                ).fetchone()
                post = json.loads(stored[0]) if stored else {}
                if (
                    post
                    and post["company"] == row["Employer"]
                    and post["title"] == row["Job title"]
                    and storage.canonical(post["url"])
                    == storage.canonical(row["Application URL"])
                ):
                    body = post.get("description") or ""
                else:
                    body = ""
            else:
                if not body or base.digest(body.encode()) != row.get(
                    "Description SHA-256"
                ):
                    body = ""
                identity = tuple(
                    row.get(k, "")
                    for k in ("Source", "Source board ID", "Source job ID")
                )
                if not all(identity):
                    body = ""
                else:
                    matches = {
                        groups[r[0]]
                        for r in db.execute(
                            "SELECT id FROM jobs WHERE source=? AND board=? AND external_id=?",
                            identity,
                        )
                    }
                    if row.get("Source keys"):
                        for source_key in json.loads(row["Source keys"]):
                            if isinstance(
                                source_key, str
                            ) and not source_key.startswith("["):
                                matches.update(
                                    groups[r[0]]
                                    for r in db.execute(
                                        "SELECT id FROM jobs WHERE canonical=?",
                                        (source_key,),
                                    )
                                )
                    if len(matches) > 1:
                        excluded.append(event | {"reason": "ambiguous identity"})
                        continue
                    group = local.setdefault(identity, next(iter(matches), key))
            if quality(body) != "usable":
                excluded.append(event | {"reason": "unverified description"})
                continue
            entries[group].append(
                event
                | {
                    "rating": MAPPING[label],
                    "description": body,
                    "description_group": base.digest(
                        " ".join(body.casefold().split()).encode()
                    ),
                }
            )
    accepted = []
    for group, events in entries.items():
        conflict = group in blocked or len({e["rating"] for e in events}) > 1
        if not conflict:
            accepted.append(events[0] | {"group": group})
        for e in events[0 if conflict else 1 :]:
            excluded.append(
                {
                    "group": group,
                    "job": e["job"],
                    "rating": e["rating"],
                    "source": e["source"],
                    "reason": "conflict" if conflict else "duplicate",
                }
            )
    return accepted, excluded


def inputs(legacy: Path) -> tuple[list[Row], Row, Row, Row]:
    history, _, _ = base.load()
    manifest, _ = base.frozen("technical-1", base.DATA)
    folder = base.ROOT / "training/technical-1" / base.DATA[:16]
    blocked = {
        json.loads(line)["job"]
        for line in (folder / "conflicts.jsonl").read_bytes().splitlines()
    }
    jobs, excluded = collect(
        history, blocked, legacy, legacy.parent / "web/leads.sqlite3"
    )
    skills = final.current(legacy)
    if not skills or any(
        s[k] not in LEVELS
        for k in ("practical", "theoretical")
        for s in skills.values()
    ):
        raise ValueError("Incompatible Skills")
    (source,) = [p for p in manifest["sources"] if p.endswith("/results.json")]
    evidence = manifest["sources"][source]
    links = qa.links(checked(legacy.parent / source, evidence))
    info = {
        "dataset": base.DATA,
        "skills": fingerprint(skills),
        "count": len(skills),
        "evidence": evidence,
        "labels": [
            {
                "job": j["job"],
                "group": j["group"],
                "source": j["source"],
                "rating": j["rating"],
                "description": base.digest(j["description"].encode()),
            }
            for j in jobs
        ],
        "excluded": excluded,
        "mapping": MAPPING,
    }
    return jobs, skills, links, info


def validation(jobs: list[Row], x: np.ndarray, reference: Row) -> Row:
    # Freeze original folds. New text duplicates follow the original example.
    folds, previous = reference["fold"], reference["prediction"]
    assigned = dict(reference["by_text"])
    for j in jobs:
        key = j["description_group"]
        assigned.setdefault(key, int(key[:8], 16) % 5)
    f = np.array([assigned[j["description_group"]] for j in jobs])
    y = base.targets(jobs, False)
    pred = np.empty_like(y)
    for i in range(5):
        mask = f == i
        if set(y[~mask]) != set(range(4)) or not mask.any():
            raise ValueError("Insufficient class or fold coverage")
        net = nn.fit(x[~mask], y[~mask], nn.SEEDS[0])
        pred[mask] = nn.predict(net, x[mask]).argmax(axis=1)
    common = [i for i, j in enumerate(jobs) if j["job"] in folds]
    old = np.array([previous[jobs[i]["job"]] for i in common])
    return {
        "reference": base.metrics(y[common], old, 4),
        "candidate": base.metrics(y[common], pred[common], 4),
        "all": base.metrics(y, pred, 4),
        "fold": f.tolist(),
        "prediction": pred.tolist(),
    }


def reference() -> Row:
    folder = base.ROOT / "training/mlp-1" / NETWORK[:16]
    cfg = checked(folder / "manifest.json", NETWORK)
    old = checked(folder / "results.json", cfg["results_sha256"])["grouped"]
    jobs, _, _ = base.load()
    if cfg["jobs"] != [j["job"] for j in jobs]:
        raise ValueError("Reference mismatch")
    return {
        "fold": dict(zip(cfg["jobs"], old["fold"], strict=True)),
        "by_text": {
            j["description_group"]: i for j, i in zip(jobs, old["fold"], strict=True)
        },
        "prediction": dict(
            zip(
                cfg["jobs"], old["four"][str(cfg["primary"])]["prediction"], strict=True
            )
        ),
    }


def verify(legacy: Path, ref: str) -> Row:
    path = shadow.artifact(legacy, ref)
    model = final.load_model(path)
    if (
        base.digest(path.read_bytes()) != ref
        or model["config"] != json.loads(final.encode(nn.PARAMS))
        or model["seed"] != nn.SEEDS[0]
        or qa.VERSION != shadow.VERSION
        or base.digest(Path(qa.__file__ or "").read_bytes()) != shadow.EXTRACTOR
    ):
        raise ValueError("Model mismatch")
    (source,) = (legacy.parent / "qualification/support-1").glob("*/results.json")
    checked(source, model["evidence"])
    p = nn.predict(model["network"], np.full((1, 12), np.nan))
    if p.shape != (1, 4) or not np.isfinite(p).all() or not np.isclose(p.sum(), 1):
        raise ValueError("Invalid output")
    return model


def train(legacy: Path) -> Row:
    active = shadow.state(legacy)["active"]
    original = verify(legacy, active)
    jobs, skills, links, info = inputs(legacy)
    columns = list(qa.DEFS)
    x = nn.matrix(
        [final.vector(j["description"], skills, links) for j in jobs], columns
    )
    results = validation(jobs, x, reference())
    network = nn.fit(x, base.targets(jobs, False), nn.SEEDS[0])
    new = sum(j["source"] == "web" for j in jobs)
    ready = network != original["network"]
    active_metrics = None
    if "validation" in original:
        previous = {
            r["job"]: p
            for r, p in zip(
                original["inputs"]["labels"],
                original["validation"]["prediction"],
                strict=True,
            )
            if r["source"] != "web"
        }
        shared = [i for i, j in enumerate(jobs) if j["job"] in previous]
        if shared:
            truth = base.targets(jobs, False)[shared]
            active_metrics = {
                "before": base.metrics(
                    truth, np.array([previous[jobs[i]["job"]] for i in shared]), 4
                ),
                "after": base.metrics(
                    truth, np.array(results["prediction"])[shared], 4
                ),
            }

    model = {
        "features": nn.FEATURE,
        "columns": columns,
        "network": network,
        "config": nn.PARAMS,
        "seed": nn.SEEDS[0],
        "evidence": info["evidence"],
        "inputs": info,
        "validation": results,
        "parent": active,
        "n": len(jobs),
        "sklearn": sklearn.__version__,
        "numpy": np.__version__,
    }
    ref = fingerprint(model)
    path = shadow.artifact(legacy, ref)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not path.exists():
        with path.open("xb") as stream:
            stream.write(final.encode(model))
    restored = verify(legacy, ref)
    probs = nn.predict(restored["network"], x)
    np.testing.assert_array_equal(probs, nn.predict(network, x))
    if not np.isfinite(probs).all() or not np.allclose(probs.sum(axis=1), 1):
        raise ValueError("Nonfinite predictions")
    if ready:
        marker = path.with_name("validated")
        if not marker.exists():
            with marker.open("x") as stream:
                stream.write(ref)
        elif marker.read_text() != ref:
            raise ValueError("Invalid validation receipt")
    return {
        "ref": ref,
        "ready": ready,
        "historical": len(jobs) - new,
        "new": new,
        "skills": len(skills),
        "excluded": len(info["excluded"]),
        "conflicts": len(
            {r["group"] for r in info["excluded"] if r["reason"] == "conflict"}
        ),
        "active_metrics": active_metrics,
        "before": results["reference"],
        "after": results["candidate"],
        "all": results["all"],
    }


def switch(legacy: Path, ref: str, rollback: bool) -> Row:
    state = shadow.state(legacy)
    model = verify(legacy, ref)
    if rollback:
        if ref != state["previous"]:
            raise ValueError("Previous version changed")
    else:
        marker = shadow.artifact(legacy, ref).with_name("validated")
        if (
            marker.read_text() != ref
            or model["parent"] != state["active"]
            or inputs(legacy)[3] != model["inputs"]
        ):
            raise ValueError("Candidate stale or unverified")
    path = legacy.parent / "training/active.json"
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        stream.write(final.encode({"active": ref, "previous": state["active"]}))
        stream.flush()
        os.fsync(stream.fileno())
    try:
        os.replace(stream.name, path)
    finally:
        Path(stream.name).unlink(missing_ok=True)
    return {"active": ref, "previous": state["active"]}


def command(legacy: Path, action: str, ref: str) -> Row:
    with (legacy.parent / "web/leads.discovery.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {"error": "Discovery or model maintenance is already running."}
        with threadpool_limits(limits=1):
            if action == "train":
                return train(legacy)
            if action in ("activate", "rollback"):
                return switch(legacy, ref, action == "rollback")
            raise ValueError("Unknown action")


if __name__ == "__main__":
    try:
        response = command(base.ROOT / "job-scout.sqlite3", sys.argv[1], sys.argv[2])
    except (ValueError, KeyError, IndexError, AssertionError, FileNotFoundError):
        response = {
            "error": "Model or training data failed validation. Check the private source files and rebuild if Skills or feedback changed."
        }
    except (sqlite3.Error, OSError):
        response = {
            "error": "Cannot access the private databases or model directory. Check local permissions and free space."
        }
    print(json.dumps(response))
