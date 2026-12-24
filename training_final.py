"""Offline full-data fit and read-only replay on preselected Web leads."""

import json
import sqlite3
from contextlib import closing
from dataclasses import asdict
from pathlib import Path
from typing import Any

import numpy as np
import scipy
import sklearn
from threadpoolctl import threadpool_limits

import lead_bank
import skill_bank
import training_baseline as base
import training_neural as nn
import training_qualifications as qa
from job_scout import registry
from job_scout.skills.extract import extract
from job_scout.skills.market import quality
from training_hybrid import NETWORK, checked

Row = dict[str, Any]


def encode(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, allow_nan=False, indent=2).encode()


def save(kind: str, record: Row) -> Path:
    raw = encode(record)
    folder = base.ROOT / "training" / kind / base.digest(raw)[:16]
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = folder / "snapshot.json"
    if path.exists():
        if path.read_bytes() != raw:
            raise ValueError("Artifact drift")
    else:
        with path.open("xb") as stream:
            stream.write(raw)
    return path


def load_model(path: Path) -> Row:
    data = path.read_bytes()
    model: Row = json.loads(data)
    if (
        base.digest(data)[:16] != path.parent.name
        or model["columns"] != list(qa.DEFS)
        or model["network"]["classes"] != [0, 1, 2, 3]
        or model["features"] != nn.FEATURE
    ):
        raise ValueError("Model integrity or feature schema mismatch")
    return model


def current(path: Path = skill_bank.INVENTORY) -> Row:
    return {
        s.identity: {
            "id": s.identity,
            "name": s.name,
            "practical": s.practical_value,
            "theoretical": s.theoretical_value,
            "practical_confirmed": s.confirmed,
            "theoretical_confirmed": s.theory_confirmed,
        }
        for s in skill_bank.load_skills(path)
    }


def changes(old: Row, new: Row) -> Row:
    return {
        "added": sorted(new.keys() - old.keys()),
        "removed": sorted(old.keys() - new.keys()),
        "changed": sorted(k for k in old.keys() & new.keys() if old[k] != new[k]),
    }


def vector(body: str, skills: Row, evidence: Row) -> Row:
    req = {k: asdict(v) for k, v in extract(body).items() if v.kind != "context"}
    return qa.extract(body, req, skills, evidence)[0]


def infer(post: Row, model: Row, skills: Row, evidence: Row) -> Row:
    body = post["description"]
    if quality(body) != "usable":
        raise ValueError("Insufficient description")
    values = vector(body, skills, evidence)
    x = nn.matrix([values], model["columns"])
    p = nn.predict(model["network"], x)[0]
    if len(p) != 4 or not np.isfinite(p).all() or not np.isclose(p.sum(), 1):
        raise ValueError("Invalid network output")
    s = float(p[3] + 0.5 * p[2])
    fit = post.get("fit")
    hybrid = None
    if (
        post.get("version") == "fit-v3"
        and isinstance(fit, (float, int))
        and 0 <= fit <= 100
    ):
        hybrid = (fit / 100 + s) / 2
    return {"features": values, "classes": p.tolist(), "S": s, "hybrid": hybrid}


def shadow(posts: list[Row], model: Row, skills: Row, evidence: Row) -> Row:
    """Preserve input order for a whole queue on missing scores or inference errors."""
    rows = []
    for rank, post in enumerate(posts, 1):
        row = {k: v for k, v in post.items() if k != "description"}
        row["original"] = rank
        try:
            row.update(infer(post, model, skills, evidence))
        except Exception as exc:  # noqa: BLE001 - fail closed at the optional ranking boundary
            row.update(hybrid=None, error=type(exc).__name__)
        rows.append(row)
    fallback = any(r["hybrid"] is None or not r["features"]["groups"] for r in rows)
    if not fallback:
        rows.sort(key=lambda r: -r["hybrid"])
    return {"fallback": fallback, "proposed": rows}


def choose(training: list[Row]) -> dict[str, list[Row]]:
    path = base.ROOT / "job-scout.sqlite3"
    if Path(str(path) + "-wal").exists():
        raise ValueError("Requires checkpointed snapshot")
    ids = {r["job"] for r in training}
    seen = {r["description_group"] for r in training}
    sample: dict[str, list[Row]] = {"Priority": [], "Review": []}
    queues = lead_bank.queues()
    with closing(
        sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)
    ) as db:
        db.row_factory = sqlite3.Row
        groups, _ = registry.link(db, persist=False)
        blocked = {r["group"] for r in training} | {groups[i] for i in ids}
        for queue, posts in sample.items():
            for lead in queues[queue]:
                i = int(lead["Job Scout ID"])
                if i not in groups or groups[i] in blocked:
                    continue
                raw = db.execute(
                    "SELECT posting,assessment FROM jobs WHERE id=?", (i,)
                ).fetchone()
                job = json.loads(raw["posting"])
                body = job["description"]
                if quality(body) != "usable" or (job["company"], job["title"]) != (
                    lead["Employer"],
                    lead["Job title"],
                ):
                    continue
                h = base.digest(" ".join(body.casefold().split()).encode())
                if h in seen:
                    continue
                fit = json.loads(raw["assessment"])["fit"] or {}
                posts.append(
                    {
                        "job": i,
                        "group": groups[i],
                        "queue": queue,
                        "description": body,
                        "description_group": h,
                        "fit": fit.get("score"),
                        "version": fit.get("version"),
                    }
                )
                seen.add(h)
                blocked.add(groups[i])
                if len(posts) == 5:
                    break
    return sample


def run() -> None:
    manifest, files = nn.read("alignment-2", nn.FEATURE)
    config = checked(
        base.ROOT / "training/mlp-1" / NETWORK[:16] / "manifest.json", NETWORK
    )
    jobs, _, _ = base.load()
    data, _ = base.frozen("technical-1", base.DATA)
    if (
        manifest["dataset"] != base.DATA
        or manifest["jobs"] != [j["job"] for j in jobs]
        or manifest["columns"] != list(qa.DEFS)
        or config["features"] != nn.FEATURE
        or encode(config["params"]) != encode(nn.PARAMS)
        or config["scripts"]["training_neural.py"]
        != base.digest(Path(nn.__file__).read_bytes())
        or manifest["script"] != base.digest(Path(qa.__file__).read_bytes())
    ):
        raise ValueError("Frozen configuration mismatch")
    skill_hash = data["sha256"]["skills.jsonl"]
    raw = (
        base.ROOT / "training/technical-1" / base.DATA[:16] / "skills.jsonl"
    ).read_bytes()
    if base.digest(raw) != skill_hash:
        raise ValueError("Frozen profile mismatch")
    frozen = {s["id"]: s for s in map(json.loads, raw.splitlines())}
    (source,) = [k for k in data["sources"] if k.endswith("/results.json")]
    evidence = qa.links(checked(base.ROOT / source, data["sources"][source]))
    live = current()
    sample = choose(jobs)
    x = nn.matrix(files["matrix.json"], manifest["columns"])
    # Validate raw-description replay against every approved feature row.
    replay = nn.matrix(
        [vector(j["description"], frozen, evidence) for j in jobs], manifest["columns"]
    )
    np.testing.assert_array_equal(replay, x)
    with threadpool_limits(limits=1):
        network = nn.fit(x, base.targets(jobs, False), config["primary"])
        path = save(
            "final-1",
            {
                "features": nn.FEATURE,
                "dataset": base.DATA,
                "skills": skill_hash,
                "evidence": data["sources"][source],
                "columns": manifest["columns"],
                "config": config["params"],
                "phase6": NETWORK,
                "seed": config["primary"],
                "network": network,
                "n": len(jobs),
                "preprocessing": "training median, empty column zero, StandardScaler",
                "numpy": np.__version__,
                "sklearn": sklearn.__version__,
                "scipy": scipy.__version__,
            },
        )
        model = load_model(path)
        np.testing.assert_array_equal(
            nn.predict(network, x), nn.predict(model["network"], x)
        )
        report = save(
            "shadow-1",
            {
                "model": path.parent.name,
                "skills": base.digest(encode(live)),
                "count": len(live),
                "changes": changes(frozen, live),
                "selection": "first five distinct unseen usable Legacy-linked Web leads per queue",
                "queues": {
                    k: shadow(v, model, live, evidence) for k, v in sample.items()
                },
            },
        )
    print(path, report, sep="\n")


if __name__ == "__main__":
    run()
