"""Isolate private inference failures without using real skills or databases."""

import json
from pathlib import Path
from unittest.mock import patch

import pytest

pytest.importorskip("sklearn")
import training_final
import web_shadow


def test_shadow_guards(tmp_path: Path) -> None:
    legacy = tmp_path / "demo.sqlite3"
    path = web_shadow.model_path(legacy)
    path.parent.mkdir(parents=True)
    path.write_text("{}")
    post = {
        "description": "Useful research description with several scientific responsibilities. "
        * 6
    }
    assert (
        json.loads(web_shadow.score(legacy, [post])[0])["fallback"]
        == "incompatible model or features"
    )
    support = tmp_path / "qualification/support-1/example/results.json"
    support.parent.mkdir(parents=True)
    support.write_text('{"reviews":[],"results":[]}')
    import hashlib

    model = {"evidence": hashlib.sha256(support.read_bytes()).hexdigest()}
    with (
        patch.object(
            web_shadow, "MODEL", hashlib.sha256(path.read_bytes()).hexdigest()
        ),
        patch.object(web_shadow, "model_path", return_value=path),
        patch.object(training_final, "load_model", return_value=model),
        patch.object(training_final, "current") as current,
    ):
        current.return_value = {}
        assert (
            json.loads(web_shadow.score(legacy, [post])[0])["fallback"]
            == "incompatible skills"
        )
        current.return_value = {
            "python": {"practical": "advanced", "theoretical": "basic"}
        }
        good = {
            "features": {"groups": 1},
            "classes": [0, 0, 1, 0],
            "S": 0.5,
            "hybrid": 0.6,
        }
        with patch.object(
            training_final,
            "infer",
            side_effect=[FloatingPointError("private text"), good],
        ):
            results = list(
                map(
                    json.loads,
                    web_shadow.score(legacy, [post, post, {"description": None}]),
                )
            )
        assert [r["fallback"] for r in results] == [
            "inference failed",
            None,
            "invalid description",
        ]
        assert results[1]["hybrid"] == 0.6
        assert "private text" not in json.dumps(results)
