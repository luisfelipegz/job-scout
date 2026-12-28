import pytest

from screening_calibration import GAP, HOLD, TITLE, strategy_e


@pytest.mark.parametrize(
    ("title", "reason", "phrase", "expected"),
    [
        ("Quantitative Researcher", "geography", "", HOLD),
        ("Quant Research Intern", TITLE, "intern", HOLD),
        ("Research Analyst Intern", TITLE, "intern", HOLD),
        ("Research Analyst Manager", TITLE, "manager", "Excluded"),
        ("Sales Intern", TITLE, "intern", "Excluded"),
        ("Scientific Computing", GAP, "", HOLD),
        (
            "Quant Research Intern",
            "student role or explicit enrollment requirement",
            "intern",
            "Excluded",
        ),
        ("Quantitative Researcher", "hard constraint failed", "", "Excluded"),
        ("Research Analyst", "authorization", "", "Excluded"),
    ],
)
def test_e(title: str, reason: str, phrase: str, expected: str) -> None:
    row = {
        "title": title,
        "guard": "",
        "D": "Excluded",
        "geography": "no: Non-US work location",
        "phrase": phrase,
        "reasons": repr((reason,)),
    }
    assert strategy_e(row) == expected
    for guard in ("application", "protected archive", "known URL", "active role"):
        assert strategy_e(dict(row, guard=guard)) == "Excluded"
    assert strategy_e(dict(row, reasons=repr((reason, "seniority")))) == "Excluded"
