import pytest

from job_scout.calibration.metrics import Point
from job_scout.calibration.refresh import (
    DemandSignal,
    grades,
    places,
    study_score,
    unique_labels,
)
from job_scout.locations import location_tier, parse_geography
from job_scout.models import JobPosting


def test_multistate_discovery() -> None:
    policy = parse_geography(
        {
            "geography": {
                "preferred": {"IL": ["Chicago"]},
                "less_preferred": {"TX": ["Austin"]},
            }
        }
    )
    job = JobPosting(
        "ashby",
        "demo",
        "1",
        "Demo",
        "Scientist",
        "https://example.com",
        "Boise, ID; Austin, TX; Chicago, IL",
    )
    assert ("Boise", "ID") in places(job.location or "", policy)
    assert ("Bellevue", "WA") in places("Bellevue, WA 98004", policy)
    assert location_tier(job, policy)[:2] == ("yes", 1)
    assert not places("London, UK", policy)


def test_manual_batch_and_metrics() -> None:
    assert unique_labels([("a", 0), ("a", 0)]) == {"a": 0}
    with pytest.raises(ValueError):
        unique_labels([("a", 2), ("a", 3)])
    pool = [Point(i, 3 if i < 9 else 1, 90 - i) for i in range(20)]
    assert grades(pool)["P@10"] == 0.9
    assert grades(pool)["P@20"] == 0.45
    with pytest.raises(ValueError):
        grades(pool + pool)


def test_learning_effort_is_separate_from_proficiency() -> None:
    rows = [DemandSignal("required", 80, True)]
    assert study_score(rows, "unknown", 20) is None

    def known(level: str, hours: int, signals: list[DemandSignal] = rows) -> float:
        v = study_score(signals, level, hours)
        assert v is not None
        return v

    assert known("none", 20) > known("working", 20)
    assert known("basic", 20) > known("basic", 60)
    assert known("basic", 20) > known(
        "basic", 20, [DemandSignal("preferred", 80, False)]
    )
    assert study_score([DemandSignal("context", 100, True)], "basic", 20) == 0


def test_same_title_is_a_review_signal_only() -> None:
    from job_scout.calibration.refresh import related_title

    assert related_title(
        "Applied scientist, experimentation",
        "Applied Scientist Experimentation - graduate",
    )
    assert not related_title("Applied Scientist", "Applied Scientist, GPU")
    assert not related_title("Data Scientist Marketing", "Data Scientist Finance")


def test_unverified_specialties() -> None:
    from job_scout.calibration.refresh import qualification_review

    assert qualification_review(
        "Proven track record of profitable live trading required."
    ) == ["live trading record"]
    assert not qualification_review(
        "Proven track record of profitable live trading preferred."
    )
    assert not qualification_review(
        "Must have experience building GPU runtimes or ML models."
    )
    assert qualification_review("Must have experience building GPU runtimes.") == [
        "gpu runtime"
    ]
    assert qualification_review("Required: vendor management.") == [
        "supplier management"
    ]
    assert not qualification_review(
        "Transformer modeling and procurement team collaboration."
    )
