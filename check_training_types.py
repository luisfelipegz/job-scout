"""Check the full byte-pinned experiment scripts with static-only annotations."""

import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

# Each experiment records its own SHA-256 in frozen manifests. Add annotations
# only in mypy's view. Fail on drift instead of skipping a changed expression.
ANNOTATIONS = {
    "training_baseline.py": {
        "CONFIG = {": """from typing import TypedDict
class Settings(TypedDict):
    seed: int
    folds: int
    C: float
    solver: str
    max_iter: int
    tol: float
CONFIG: Settings = {""",
    },
    "training_neural.py": {
        "return exp / exp.sum(axis=1, keepdims=True)": "probabilities: np.ndarray = exp / exp.sum(axis=1, keepdims=True)\n    return probabilities",
    },
    "training_qualifications.py": {
        "result = {k: set()": "result: dict[str, set[str]] = {k: set()",
    },
    "training_hybrid.py": {
        "return json.loads(data)": "payload: Row = json.loads(data)\n    return payload",
        "return sum((2**g": "total: float = sum((2**g",
        "enumerate(grades[:k]))": "enumerate(grades[:k]))\n        return total",
    },
}


def main() -> int:
    with TemporaryDirectory() as tmp:
        args = [sys.executable, "-m", "mypy", "--follow-imports=silent", *sys.argv[1:]]
        for filename, changes in ANNOTATIONS.items():
            source = Path(filename).read_text()
            for original, annotated in changes.items():
                if source.count(original) != 1:
                    raise ValueError(f"Review type annotations for {filename}")
                source = source.replace(original, annotated)
            overlay = Path(tmp) / filename
            overlay.write_text(source)
            args.extend(["--shadow-file", filename, str(overlay)])
        return subprocess.call(
            [*args, *ANNOTATIONS, "training_final.py", "web_retrain.py"]
        )


if __name__ == "__main__":
    sys.exit(main())
