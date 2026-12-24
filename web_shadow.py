"""Private, best-effort batch inference. Only the child imports the ML stack."""

import hashlib
import json
import os
import re
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

MODEL = "384c5cbd23b6f9257efc4827e4bd64890c238bdeb6177a9cc5a482eb293ea7d1"
EXTRACTOR = "950d7413deee947d2a2ebdc2ba5d098e2bebdaa9cc00a302ac730f028b2a6fc8"
VERSION = "alignment-2"
ROOT = Path(__file__).resolve().parent
PYTHON = Path("/opt/anaconda3/bin/python3")
Row = dict[str, Any]


def state(legacy: Path) -> Row:
    path = legacy.parent / "training/active.json"
    if not path.exists():
        return {"active": MODEL, "previous": None}
    data: Row = json.loads(path.read_bytes())
    for key in ("active", "previous"):
        if not re.fullmatch("[0-9a-f]{64}", data[key]):
            raise ValueError("Invalid model reference")
    return data


def artifact(legacy: Path, ref: str) -> Path:
    if not re.fullmatch("[0-9a-f]{64}", ref):
        raise ValueError("Invalid model fingerprint")
    return (
        legacy.parent
        / "training"
        / ("final-1" if ref == MODEL else "candidates-1")
        / ref[:16]
        / "snapshot.json"
    )


def metadata(
    reason: str | None, skills: str | None = None, *, ref: str = MODEL, **scores: Any
) -> str:
    return json.dumps(
        {
            "model": "final-1" if ref == MODEL else "candidates-1",
            "fingerprint": ref,
            "extractor": VERSION,
            "skills": skills,
            "timestamp": datetime.now(UTC).isoformat(),
            "fallback": reason,
            "classes": None,
            "S": None,
            "hybrid": None,
            **scores,
        },
        allow_nan=False,
        sort_keys=True,
    )


def ordering_score(raw: str) -> float | None:
    try:
        data = json.loads(raw)
        score = data["hybrid"]
        if (
            not data["fallback"]
            and re.fullmatch("[0-9a-f]{64}", data["fingerprint"])
            and data["extractor"] == VERSION
            and isinstance(score, (float, int))
            and 0 <= score <= 1
        ):
            return float(score)
    except (ValueError, TypeError, KeyError):
        return None
    return None


def model_path(legacy: Path) -> Path:
    return artifact(legacy, state(legacy)["active"])


def batch(legacy: Path, posts: list[Row]) -> list[str]:
    if not posts:
        return []
    reason = "shadow unavailable"
    ref = MODEL
    try:
        ref = state(legacy)["active"]
        if not model_path(legacy).is_file():
            reason = "missing model"
        else:
            result = subprocess.run(
                [
                    str(PYTHON),
                    "-B",
                    str(Path(__file__).resolve()),
                    str(legacy.resolve()),
                ],
                input=json.dumps(posts),
                text=True,
                capture_output=True,
                check=True,
                timeout=15,
                cwd=ROOT,
                env={**os.environ, "PYTHONPATH": str(ROOT / "src")},
            )
            values = json.loads(result.stdout)
            if (
                isinstance(values, list)
                and len(values) == len(posts)
                and all(
                    isinstance(v, str) and json.loads(v)["fingerprint"] == ref
                    for v in values
                )
            ):
                return values
            reason = "invalid shadow response"
    except subprocess.TimeoutExpired:
        reason = "shadow timeout"
    except Exception:  # noqa: BLE001 - the optional runtime cannot block discovery
        reason = "shadow runtime unavailable"
    return [metadata(reason, ref=ref) for _ in posts]


def score(legacy: Path, posts: list[Row]) -> list[str]:
    from functools import partial

    import training_baseline as base
    import training_final as final
    import training_qualifications as qa
    from job_scout.skills.market import quality
    from skill_bank import LEVELS
    from training_hybrid import checked

    ref = state(legacy)["active"]
    record = partial(metadata, ref=ref)
    stage = "incompatible model or features"
    fingerprint = None
    try:
        path = model_path(legacy)
        model = final.load_model(path)
        if (
            base.digest(path.read_bytes()) != ref
            or qa.VERSION != VERSION
            or base.digest(Path(qa.__file__ or "").read_bytes()) != EXTRACTOR
        ):
            raise ValueError(stage)
        stage = "incompatible project evidence"
        (source,) = (legacy.parent / "qualification/support-1").glob("*/results.json")
        evidence = qa.links(checked(source, model["evidence"]))
        stage = "incompatible skills"
        skills = final.current(legacy)
        if not skills or any(
            s[d] not in LEVELS
            for s in skills.values()
            for d in ("practical", "theoretical")
        ):
            raise ValueError(stage)
        fingerprint = hashlib.sha256(final.encode(skills)).hexdigest()
    except Exception:  # noqa: BLE001 - redact private paths and evidence
        return [record(stage) for _ in posts]
    results = []
    for post in posts:
        reason = "invalid description"
        try:
            if quality(post["description"]) != "usable":
                results.append(record(reason, fingerprint))
                continue
            reason = "inference failed"
            prediction = final.infer(post, model, skills, evidence)
            if not prediction["features"]["groups"]:
                results.append(record("no qualification groups", fingerprint))
            elif prediction["hybrid"] is None:
                results.append(record("incompatible fit score", fingerprint))
            else:
                results.append(record(None, fingerprint, **prediction))
        except Exception:  # noqa: BLE001 - isolate individual malformed postings
            results.append(record(reason, fingerprint))
    return results


if __name__ == "__main__":
    print(json.dumps(score(Path(sys.argv[1]), json.load(sys.stdin))))
