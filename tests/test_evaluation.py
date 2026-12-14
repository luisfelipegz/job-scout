from math import log2
from pathlib import Path

import pytest

from job_scout.evaluation import load_cases, main, metrics

ROOT = Path(__file__).parents[1]


def test_metrics() -> None:
    assert metrics([3] * 10) == (1, 1)
    assert metrics([0] * 10) == (0, 0)
    p, n = metrics([0, 2] + [0] * 8 + [3])
    assert p == 0.1
    assert n == pytest.approx((3 / log2(3)) / (7 + 3 / log2(3)))
    with pytest.raises(ValueError):
        metrics([3] * 9)


@pytest.mark.parametrize(
    "row",
    [
        "a,T,D,4,human",
        "a,T,D,-1,human",
        "a,T,D,,human",
        "a,T,D,3,auto",
        "a,T,D,3,human\na,T2,D,0,human",
        "a,T,D,3,human\nb,T,D,0,human",
        "a,T,D,3,human\nb,U,D,3,synthetic",
    ],
)
def test_invalid_csv(tmp_path: Path, row: str) -> None:
    file = tmp_path / "labels.csv"
    file.write_text("id,title,description,label,origin\n" + row)
    with pytest.raises(ValueError):
        load_cases(file)


def test_evaluation(capsys: pytest.CaptureFixture[str]) -> None:
    args = [
        "--labels",
        str(ROOT / "evaluation/synthetic-v1.csv"),
        "--profile",
        str(ROOT / "examples/profile.example.toml"),
        "--search",
        str(ROOT / "examples/search.example.toml"),
        "--split",
        "dev",
    ]
    main(args)
    out = capsys.readouterr().out
    assert "SYNTHETIC" in out and "false positives" in out and "false negatives" in out
    assert "Unknown judged ineligible:" in out and "skill-count" in out
    main(args)
    assert capsys.readouterr().out == out


def test_private_csv_format(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # Exercise the human input branch with temporary test data only.
    path = tmp_path / "relevance_labels.csv"
    path.write_text(
        "id,title,description,label,origin\n"
        + "".join(
            f'{i},Developer {i},"Build models,\nusing Python.",{i % 4},human\n'
            for i in range(11)
        )
    )
    cases = load_cases(path)
    assert (
        len(cases) == 11 and cases[0].job.description == "Build models,\nusing Python."
    )
    main(
        [
            "--labels",
            str(path),
            "--profile",
            str(ROOT / "examples/profile.example.toml"),
            "--split",
            "test",
        ]
    )
    out = capsys.readouterr().out
    assert (
        "HUMAN labels (user-declared)" in out
        and "No eligibility labels supplied" in out
    )
    assert "Developer" not in out


def test_frozen_fixture(capsys: pytest.CaptureFixture[str]) -> None:
    main(
        [
            "--labels",
            str(ROOT / "evaluation/synthetic-v1.csv"),
            "--profile",
            str(ROOT / "examples/profile.example.toml"),
            "--search",
            str(ROOT / "examples/search.example.toml"),
        ]
    )
    out = capsys.readouterr().out
    assert "fit-v1 Precision@10=0.700 nDCG@10=0.896" in out
    assert "skill-count Precision@10=0.600 nDCG@10=0.848" in out
    assert out.count("Unknown judged ineligible: 0") == 2
