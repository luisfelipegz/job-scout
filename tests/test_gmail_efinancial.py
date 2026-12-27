"""Synthetic eFinancialCareers mail. No remote resources or personal evidence."""

import base64
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import pytest

import gmail_alerts as alerts
import gmail_efinancial as ef
from gmail_diagnostics import inspect
from gmail_discovery import Batch, collect


def part(body: str, kind: str = "plain") -> dict:
    return {
        "mimeType": f"text/{kind}",
        "body": {"data": base64.urlsafe_b64encode(body.encode()).decode()},
    }


def url(n: int) -> str:
    return f"https://www.efinancialcareers.com/jobs-USA-Chicago-Research_Scientist_{n}.id{10000 + n}"


def card(n: int, layout: int) -> str:
    title = f"Research Scientist {n}"
    company = f"Example {n}"
    loc = "Chicago, United States"
    if layout == 1:
        body = f"{title} | {company}\n{loc}\n\nPermanent\nCompetitive"
    elif layout == 10:
        body = f"{title}\n{company}, {loc}\n\nPermanent\nSalary: Competitive"
    else:
        body = f"{title}\n{company}\n{loc}\nHybrid\nPermanent"
    return f"{body}\n\n\n\tApply now: {url(n)}?utm_source=synthetic\n\n"


@pytest.mark.parametrize("size", [1, 10, 20])
def test_formats(size: int) -> None:
    text = "Latest jobs picked for you\n\n" + "".join(
        card(i, size) for i in range(size)
    )
    html = '<a href="https://post.spmailtechnolo.com/f/a/example">Wrong title</a>'
    data = {
        "mimeType": "multipart/alternative",
        "parts": [part(html, "html"), part(text)],
    }
    cards = alerts.extract(data, ef.PROVIDER, "test", "date")
    assert len(cards) == size
    for i, c in enumerate(cards):
        assert (c.title, c.employer, c.location) == (
            f"Research Scientist {i}",
            f"Example {i}",
            "Chicago, United States (Hybrid)"
            if size == 20
            else "Chicago, United States",
        )
        assert c.url == url(i) and ef.identifier(c.url) == str(10000 + i)
        assert c.salary == ("Competitive" if size != 20 else "")
        assert c.employment_type == "Permanent" and not c.conflict
        assert c.ef_version == ef.VERSION


def test_boundaries_and_unknowns() -> None:
    body = (
        card(1, 20)
        + f"Apply now: {url(2)}\n\n"
        + f"Research Scientist 3\n\nFull-time\n\nApply now:\n{url(3)}\n"
        + card(4, 10)
    )
    first, missing, title, last = alerts.extract(part(body), ef.PROVIDER, "test", "")
    assert first.employer == "Example 1" and last.employer == "Example 4"
    assert not any(
        (
            missing.title,
            missing.employer,
            missing.location,
            title.employer,
            title.location,
        )
    )
    assert (
        title.title == "Research Scientist 3" and title.employment_type == "Full-time"
    )


def test_mime_and_conflicting_alias() -> None:
    text = f"Research Scientist 1\n\nApply now: {url(1)}"
    html = f'<a href="{url(1)}">Research Scientist 1 at Demo</a>'
    payload = {
        "mimeType": "multipart/alternative",
        "parts": [part(html, "html"), part(text)],
    }
    (first,) = alerts.extract(payload, ef.PROVIDER, "first", "")
    assert first.employer == "Demo"
    (second,) = alerts.extract(
        part(card(1, 20).replace("USA-Chicago", "US-Chicago")),
        ef.PROVIDER,
        "second",
        "",
    )
    batch = Batch({"first": [first], "second": [second]})
    assert len(batch.links) == len(batch.conflicts) == 1
    assert batch.summary()["gmail_duplicates"] == 1
    merged = alerts.combine(next(iter(batch.links.values())))
    assert set(merged.alternatives["employer"]) == {"Demo", "Example 1"}


def test_tracking_and_untrusted_hosts() -> None:
    for bad in [
        "http://www.efinancialcareers.com/jobs-example.id22",
        "https://efinancialcareers.com.invalid/jobs-test.id22",
        "https://post.spmailtechnolo.com/f/a/123",
        "https://www.efinancialcareers.com/jobs-test.idabc",
    ]:
        assert not ef.identifier(bad)
        assert not alerts.extract(
            part("Scientist at Demo\nApply now: " + bad), ef.PROVIDER, "test", ""
        )


def test_recovery(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = tmp_path / "leads.sqlite3"
    batches = [
        (1, [0]),
        (10, range(10)),
        (20, range(10, 30)),
        (10, range(10)),
        (20, range(25, 45)),
    ]
    fresh = {
        str(i): alerts.extract(
            part("".join(card(k, size) for k in ids)), ef.PROVIDER, str(i), "date"
        )
        for i, (size, ids) in enumerate(batches)
    }
    prior = {
        key: [alerts.Alert(key, "date", ef.PROVIDER, c.url, parser=4) for c in cards]
        for key, cards in fresh.items()
    }
    prior["other"] = [
        alerts.Alert(
            "other",
            "date",
            "linkedin",
            "https://www.linkedin.com/jobs/view/10000",
            title="Scientist",
            parser=4,
        )
    ]
    with closing(sqlite3.connect(path)) as db, db:
        Batch(prior).store(db)
    with (
        patch("gmail_discovery.scan", return_value=(fresh, 5, 0)) as fake,
        patch("gmail_discovery.retrieve", return_value=[]),
    ):
        batch = collect(tmp_path, path, [])
        assert fake.call_args.args[1] == {"other"} and set(
            fake.call_args.kwargs["retry"]
        ) == set(fresh)
        assert not batch.conflicts and len(batch.links) == 45
        assert batch.summary()["gmail_duplicates"] == 16
        with closing(sqlite3.connect(path)) as db, db:
            batch.store(db)
            batch.record_coverage(db)
            for (raw,) in db.execute("select evidence from gmail_postings"):
                for c in json.loads(raw).values():
                    if c["platform"] == ef.PROVIDER:
                        assert c["title"] and c["history"][0]["title"] == ""
            assert db.execute("pragma integrity_check").fetchone() == ("ok",)
            assert db.execute("pragma foreign_key_check").fetchall() == []
        snapshot = path.read_bytes()
        fake.return_value = ({}, 0, 0)
        again = collect(tmp_path, path, [])
        assert not again.links and not fake.call_args.kwargs["retry"]
        assert fake.call_args.args[1] == set(prior)
        report = inspect(path, provider=ef.PROVIDER, summary=True)
        counts = report["counts"]
        assert (
            counts["unique_posting_ids"] == 45 and counts["duplicate_references"] == 16
        )
        assert (
            counts["extracted_references"]
            == counts["valid_titles"]
            == counts["valid_employers"]
            == counts["valid_locations"]
            == 61
        )
        inspect(path, provider=ef.PROVIDER)
        out = capsys.readouterr().out
        assert "synthetic" not in out and "linkedin.com" not in out and "10044" in out
        assert snapshot == path.read_bytes()


def test_no_title_invention_or_neighbor_transfer() -> None:
    text = (
        card(1, 20)
        + f"Demo LLC\nChicago, IL\n\nApply now: {url(2)}\n\nChicago, IL\n\nApply now: {url(3)}"
    )
    _, second, third = alerts.extract(part(text), ef.PROVIDER, "test", "date")
    assert not second.title and not third.title
    assert second.employer == "Demo LLC" and not third.employer


def test_mime_split_without_following_tracking() -> None:
    text = f"Research Scientist 4\nExample New York, United States\n\nFull-time\n\nApply now: {url(4)}"
    html = '<a href="https://post.spmailtechnolo.com/example">Unrelated</a><p>Example</p><p>New York, United States</p>'
    (card_,) = alerts.extract(
        {
            "mimeType": "multipart/alternative",
            "parts": [part(html, "html"), part(text)],
        },
        ef.PROVIDER,
        "test",
        "date",
    )
    assert (card_.employer, card_.location) == ("Example", "New York, United States")


def aligned(text: str, link: str = url(1)) -> alerts.Alert:
    (result,) = alerts.extract(
        part(f"{text}\n\nApply now: {link}"), ef.PROVIDER, "sample", "date"
    )
    return result


@pytest.mark.parametrize(
    "title",
    [
        "Research Scientist | Applied AI | Risk",
        "Research at Scale",
        "Research • Optimization",
        "Analyst · Credit",
    ],
)
def test_separators_inside_title(title):
    c = aligned(f"{title}\nExample Ltd\nSão Paulo, Brazil")
    assert (c.title, c.employer, c.location) == (
        title,
        "Example Ltd",
        "São Paulo, Brazil",
    )


@pytest.mark.parametrize("separator", [" | ", " at ", " • ", " · "])
def test_combined_title_company(separator):
    c = aligned(f"Research Scientist 1{separator}Example\nZürich, Switzerland")
    assert (c.title, c.employer, c.location) == (
        "Research Scientist 1",
        "Example",
        "Zürich, Switzerland",
    )


def test_missing_primary_fields():
    missing_employer = aligned("Research Scientist 1\nChicago, United States")
    assert (
        not missing_employer.employer
        and missing_employer.location == "Chicago, United States"
    )
    missing_location = aligned("Research at Scale\nExample LLC")
    assert (
        missing_location.title,
        missing_location.employer,
        missing_location.location,
    ) == ("Research at Scale", "Example LLC", "")
    assert not aligned("Location: Example Ltd").location
    assert not aligned("Research Scientist 1\nExample LLC\nOther Corp").location


def test_conflicting_geography_and_url_corroboration():
    c = aligned(
        "Research Scientist 1\nExample LLC\nChicago, United States\nLondon, United Kingdom"
    )
    assert c.conflict and len(c.alternatives["location"]) == 2
    link = url(1).replace("Research_Scientist_1", "Research_at_Scale")
    c = aligned("Research at Scale\nParis, France", link)
    assert (
        c.title == "Research at Scale"
        and not c.employer
        and c.location == "Paris, France"
    )


def test_incomplete_reference_preserves_terms():
    terms = aligned("Permanent")
    assert terms.employment_type == "Permanent" and not any(
        (terms.title, terms.employer, terms.location)
    )
    full = aligned("Research Scientist 1\nDemo LLC\nOslo, Norway")
    for cards in ([terms, full], [full, terms]):
        c = alerts.combine(cards)
        assert (c.title, c.employer, c.location, c.employment_type) == (
            "Research Scientist 1",
            "Demo LLC",
            "Oslo, Norway",
            "Permanent",
        )


def test_revision_two_scope_and_replay(tmp_path):
    from dataclasses import replace

    path = tmp_path / "leads.sqlite3"
    link = url(1).replace("Research_Scientist_1", "Research__Risk__Credit")
    old = alerts.Alert(
        "digest",
        "date",
        ef.PROVIDER,
        link,
        "Research",
        "Risk | Credit",
        "Example Ltd",
        parser=4,
        ef_version=1,
    )
    good = replace(
        old,
        url=url(2),
        title="Research Scientist 2",
        employer="Demo",
        location="Berlin, Germany",
    )
    prior = {
        "digest": [old, good],
        "optional": [replace(good, message="optional", url=url(3))],
        "partial": [replace(good, message="partial", url=url(4), location="")],
    }
    with closing(sqlite3.connect(path)) as db, db:
        Batch(prior).store(db)
        db.execute("ALTER TABLE gmail_messages ADD COLUMN ef_version INTEGER DEFAULT 1")
    fixed = replace(
        aligned("Research | Risk | Credit\nExample Ltd\nMontréal, Canada", link),
        message="digest",
    )
    fresh = {
        "digest": [fixed, replace(good, ef_version=2)],
        "partial": [replace(prior["partial"][0], ef_version=2)],
    }
    with (
        patch("gmail_discovery.scan", return_value=(fresh, 2, 0)) as mock,
        patch("gmail_discovery.retrieve", return_value=[]),
    ):
        b = collect(tmp_path, path, [])
        assert mock.call_args.kwargs["retry"] == ("digest", "partial")
        assert {c.url for group in b.messages.values() for c in group} == {link}
        assert b.ef_incomplete == {"partial"}
        with closing(sqlite3.connect(path)) as db, db:
            b.store(db)
            records = {
                c["url"]: c
                for (raw,) in db.execute("SELECT evidence FROM gmail_postings")
                for c in json.loads(raw).values()
            }
            assert records[link]["history"][0]["location"] == "Example Ltd"
            assert (
                records[link]["ef_version"] == 2 and records[url(2)]["ef_version"] == 1
            )
            assert records[url(4)]["ef_version"] == 1
        mock.return_value = ({"partial": []}, 1, 0)
        retry = collect(tmp_path, path, [])
        assert mock.call_args.kwargs["retry"] == ("partial",)
        assert retry.ef_incomplete == {"partial"}
        with closing(sqlite3.connect(path)) as db, db:
            retry.store(db)
            assert db.execute(
                "SELECT ef_version,ef_v2_failures FROM gmail_messages WHERE message_id='partial'"
            ).fetchone() == (1, 2)
        mock.return_value = ({}, 0, 0)
        assert (
            not collect(tmp_path, path, []).links and not mock.call_args.kwargs["retry"]
        )


def test_combined_after_internal_separator_and_remote():
    link = url(1).replace("Research_Scientist_1", "Research_at_Scale")
    c = aligned("Research at Scale | Example\nSingapore", link)
    assert (c.title, c.employer, c.location) == (
        "Research at Scale",
        "Example",
        "Singapore",
    )
    c = aligned("Research at Scale\nExample\nRemote", link)
    assert (c.title, c.employer, c.location) == (
        "Research at Scale",
        "Example",
        "Remote",
    )


def test_combined_geographic_conflict():
    c = aligned("Research Scientist 1 | Demo\nParis, France\nBoston, MA")
    assert c.conflict and c.employer == "Demo"
    assert c.alternatives["location"] == ["Paris, France", "Boston, MA"]


def test_recovery_predicates():
    from dataclasses import replace

    base = aligned("Research Scientist 1\nExample LLC\nTokyo, Japan")
    assert not ef.needs_recovery(base)
    assert ef.needs_recovery(replace(base, employer=""))
    assert ef.needs_recovery(replace(base, location="Example Corporation"))
    assert ef.needs_recovery(replace(base, title="Research", employer="Scientist | 1"))


def test_digest_internal_delimiters_and_total_pay():
    title = "Credit Risk | Alternative Assets | London"
    c = aligned(f"{title}\nExample Ltd\nBoston, United States\nTotal Comp - $350,000")
    assert (c.title, c.employer, c.location, c.salary) == (
        title,
        "Example Ltd",
        "Boston, United States",
        "Total Comp - $350,000",
    )


def test_single_conditions_after_combined_identity():
    pay = "Very competitive compensation/high payout"
    terms = f"Remote\nPermanent\n{pay}"
    c = aligned(
        f"Proprietory Analyst (Research) | Example Markets\nBoston, United States\n\n{terms}"
    )
    assert (c.title, c.employer, c.location, c.employment_type, c.salary) == (
        "Proprietory Analyst (Research)",
        "Example Markets",
        "Boston, United States (Remote)",
        "Permanent",
        pay,
    )
    empty = aligned(terms)
    assert not empty.title and not empty.employer


@pytest.mark.parametrize(
    "pay",
    ["150,000 - 210,000 plus bonus", "Base $125,000 plus benefits", "£90,000–£120,000"],
)
def test_digest_amount_not_a_location(pay):
    c = aligned(f"Research Scientist 1\nExample Ltd\nBoston, MA\nHybrid\n{pay}")
    assert not c.conflict and c.salary == pay and c.location.startswith("Boston, MA")
    assert not aligned("Compensation Analyst\nExample Ltd\nBoston, MA").salary


def test_failed_conflicting_target_can_recover_on_next_run(tmp_path: Path) -> None:
    from dataclasses import replace

    path = tmp_path / "leads.sqlite3"
    corrected = aligned("Research Scientist 1\nExample Ltd\nBoston, MA")
    original = replace(corrected, employer="", ef_version=1)
    with closing(sqlite3.connect(path)) as db, db:
        Batch({"sample": [original]}).store(db)
    with (
        patch("gmail_discovery.scan") as scan,
        patch("gmail_discovery.retrieve", return_value=[]),
    ):
        for result in [replace(corrected, conflict=True), corrected]:
            scan.return_value = ({"sample": [result]}, 1, 0)
            batch = collect(tmp_path, path, [])
            assert scan.call_args.kwargs["retry"] == ("sample",)
            with closing(sqlite3.connect(path)) as db, db:
                batch.store(db)
                raw = db.execute("SELECT evidence FROM gmail_postings").fetchone()[0]
                record = json.loads(raw)["sample"]
                if result.conflict:
                    assert record["ef_version"] == 1 and not record["employer"]
                else:
                    assert (
                        record["ef_version"] == 2
                        and record["employer"] == "Example Ltd"
                    )
                    assert len(record["history"]) == 1
        scan.return_value = ({}, 0, 0)
        assert not collect(tmp_path, path, []).links
        assert not scan.call_args.kwargs["retry"]
