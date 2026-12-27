"""Fictional tracker, local SQLite and a simulated atomic Sheets service."""

import json
import sqlite3
from collections.abc import Iterator
from copy import deepcopy
from dataclasses import asdict
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest

from job_scout import registry, storage
from job_scout.config import Company
from job_scout.models import JobPosting
from job_scout.sheets import google
from job_scout.sheets.google import Data, Google
from job_scout.sheets.plan import Action
from job_scout.sheets.sync import state_for, sync
from job_scout.sheets.workbook import HEADERS, LOG, STAGES, Book, literal

KEY = "fictional-tracker"
STAMP = "2026-01-08T12:00:00+00:00"
APPLY = Action(1, None, "2026-01-06", "CV-X", "Research")


def tab(title: str, i: int, headers: list[str]) -> Data:
    return {
        "properties": {
            "title": title,
            "sheetId": i,
            "gridProperties": {"rowCount": 10},
        },
        "data": [
            {
                "rowData": [{"values": []} for _ in range(3)]
                + [{"values": [literal(x) for x in headers]}]
            }
        ],
    }


def row(t: Data, n: int) -> list[Data]:
    rows = t["data"][0]["rowData"]
    while len(rows) < n:
        rows.append({"values": []})
    cells: list[Data] = rows[n - 1]["values"]
    while len(cells) < 26:
        cells.append({})
    return cells


def fixture_book() -> Data:
    tabs = [
        tab("Dashboard", 0, []),
        tab("Applications", 1, HEADERS),
        tab("CV Versions", 2, ["CV ID"]),
        tab("Activity Log", 3, LOG),
        tab("Lists", 4, []),
    ]
    row(tabs[0], 4)[1] = {
        "userEnteredValue": {"formulaValue": "=COUNT(Applications!A5:A)"},
        "effectiveValue": {"numberValue": 1},
    }
    row(tabs[2], 5)[0] = literal("CV-X")
    for n in (5, 6, 7):
        cells = row(tabs[1], n)
        cells[0]["userEnteredFormat"] = {"numberFormat": {"type": "DATE"}}
        cells[13] = {
            "userEnteredValue": {"formulaValue": f'=IF(A{n}="","",TODAY()-A{n})'}
        }
        for c, labels in [(3, ["Research"]), (9, ["CV-X"]), (11, list(STAGES))]:
            cells[c]["dataValidation"] = {
                "condition": {
                    "type": "ONE_OF_LIST",
                    "values": [{"userEnteredValue": v} for v in labels],
                }
            }
    for c, v in {
        0: 45000,
        1: "Previous",
        2: "Previous role",
        7: "https://example.org/old",
        9: "CV-X",
        11: "Applied",
        14: "Keep me",
    }.items():
        row(tabs[1], 5)[c].update(literal(v))
    return {"spreadsheetId": KEY, "sheets": tabs}


class Server(Google):
    def __init__(self) -> None:
        self.data = fixture_book()
        self.writes = 0
        self.fail = False

    def request(self, requests: list[Data] | None = None) -> Data:
        if requests is None:
            return deepcopy(self.data)
        self.writes += 1
        tabs = self.data["sheets"]
        for req in requests:
            if "addSheet" in req:
                tabs.append(
                    {
                        "properties": req["addSheet"]["properties"],
                        "data": [{"rowData": []}],
                    }
                )
            if "updateCells" in req:
                body = req["updateCells"]
                assert body["fields"] == "userEnteredValue"
                p = body["start"]
                assert p["sheetId"] in (1, 5)
                cells = row(tabs[p["sheetId"]], p["rowIndex"] + 1)
                for i, c in enumerate(body["rows"][0]["values"], p["columnIndex"]):
                    cells[i].update(c)
        row(tabs[0], 4)[1]["effectiveValue"]["numberValue"] = sum(
            bool(row(tabs[1], i)[0].get("userEnteredValue")) for i in range(5, 8)
        )
        if self.fail:
            raise httpx.ReadTimeout("interrupted after commit")
        return {}


@pytest.fixture
def db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[sqlite3.Connection]:
    monkeypatch.chdir(tmp_path)
    google.directory()
    google.save(
        "client.json", {"installed": {"client_id": "fixture", "client_secret": "mock"}}
    )
    with (
        storage.database(tmp_path / "test.db", create=True) as conn,
        patch("job_scout.storage.now", return_value=STAMP),
    ):
        registry.register(conn, [Company("Example", "example")])
        job = JobPosting(
            "greenhouse",
            "example",
            "55",
            "Example",
            "=Research",
            "https://example.org/jobs/55",
            "Boston",
        )
        evidence = {
            "fit": {"score": 90, "coverage": 0.9, "components": {}},
            "priority": {
                "value": 81.0,
                "authorization": {"checks": []},
                "geo": {"factor": 1, "reason": "test"},
            },
            "decision": {"categories": {"ml": "role"}},
            "reason": "ok",
        }
        conn.execute(
            """INSERT INTO jobs(id,source,board,external_id,first_seen,last_seen,canonical,content_hash,posting,settings,assessment,queue)
            VALUES(1,'greenhouse','example','55',?,?,?,'hash',?,'config',?,'priority')""",
            (
                STAMP,
                STAMP,
                storage.canonical(job.url),
                json.dumps(asdict(job)),
                json.dumps(evidence),
            ),
        )
        conn.execute(
            "INSERT INTO publication VALUES(1,'2026-01-07T12:00:00+00:00',NULL,NULL,'test','high')"
        )
        conn.commit()
        yield conn


def approved(db: sqlite3.Connection, api: Server, action: Action | None = None) -> None:
    sync(db, KEY, api, dry=True, action=action)
    sync(db, KEY, api, approval=google.read("preview.json")["token"], action=action)


def test_approval_and_idempotence(db: sqlite3.Connection) -> None:
    api = Server()
    baseline = deepcopy(api.data["sheets"])
    with pytest.raises(ValueError, match="dry-run"):
        sync(db, KEY, api)
    assert not bool(api.writes)
    approved(db, api)
    assert baseline == api.data["sheets"][:5]
    lead = row(api.data["sheets"][5], 2)
    assert lead[3] == literal("=Research") and lead[12] == literal("Apply ASAP")
    sync(db, KEY, api)
    assert api.writes == 1
    with patch("job_scout.storage.now", return_value="2026-01-15T00:00:00+00:00"):
        sync(db, KEY, api)
    assert lead[12] == literal("moderate") and lead[10] == literal(7)
    assert list(google.ROOT.glob("backup-*.json"))


def test_application_and_inbound_stage(db: sqlite3.Connection) -> None:
    api = Server()
    approved(db, api)
    history = deepcopy(row(api.data["sheets"][1], 5))
    with pytest.raises(ValueError, match="CV ID"):
        sync(
            db,
            KEY,
            api,
            dry=True,
            action=Action(1, None, "2026-01-06", "bad", "Research"),
        )
    approved(db, api, APPLY)
    apps = api.data["sheets"][1]
    assert history == row(apps, 5)
    cells = row(apps, 6)
    assert cells[13]["userEnteredValue"]["formulaValue"] == '=IF(A6="","",TODAY()-A6)'
    assert "dataValidation" in cells[9] and cells[0]["userEnteredFormat"]
    assert not cells[10] and not cells[12] and not cells[14]
    assert Book(api.data, KEY).total == 2
    with pytest.raises(ValueError, match="linked"):
        sync(db, KEY, api, dry=True, action=APPLY)
    cells[11].update(literal("Interview"))
    cells[14].update(literal("Manual note"))
    row(api.data["sheets"][3], 5)[:4] = [
        literal(v) for v in [46000, "Example", "=Research", "Recruiter reply"]
    ]
    sync(db, KEY, api)
    sync(db, KEY, api)
    assert db.execute("SELECT application FROM jobs").fetchone()[0] == "interview"
    assert [
        tuple(r) for r in db.execute("SELECT job,origin FROM submission_events")
    ] == [(1, "linked")]
    assert (
        db.execute(
            "SELECT count(*) FROM events WHERE note LIKE 'Activity Log%'"
        ).fetchone()[0]
        == 1
    )
    assert cells[14] == literal("Manual note") and api.writes == 2
    storage.track(db, 1, None, "offer", None)
    cells[11].update(literal("Rejected"))
    with pytest.raises(ValueError, match="Conflicting"):
        sync(db, KEY, api)


def test_matching_and_link(db: sqlite3.Connection) -> None:
    api = Server()
    existing = row(api.data["sheets"][1], 5)
    existing[7] = literal("https://example.org/jobs/55?utm_source=web")
    assert "Hold #1" in sync(db, KEY, api, dry=True)
    with pytest.raises(ValueError, match="existing"):
        sync(db, KEY, api, dry=True, action=APPLY)
    approved(db, api, Action(1, 5))
    assert state_for(db, KEY)["links"]["1"]["row"] == 5
    assert Book(api.data, KEY).total == 1
    sync(db, KEY, api)
    assert api.writes == 1


def test_manual_edits(db: sqlite3.Connection) -> None:
    api = Server()
    approved(db, api)
    cells = row(api.data["sheets"][5], 2)
    cells[14] = literal("Interested")
    sync(db, KEY, api)
    assert db.execute("SELECT feedback FROM jobs").fetchone()[0] == "interested"
    cells[14] = literal("Applied")
    sync(db, KEY, api, daily_only=True)
    sync(db, KEY, api)
    assert db.execute("SELECT application FROM jobs").fetchone()[0] == "applied"
    assert (
        db.execute("SELECT count(*) FROM decisions WHERE action='applied'").fetchone()[
            0
        ]
        == 1
    )
    assert not db.execute("SELECT * FROM submission_events").fetchall()
    assert cells[14] == literal("Applied")
    assert Book(api.data, KEY).total == 1
    cells[3] = literal("Edited")
    with pytest.raises(ValueError, match="edited manually"):
        sync(db, KEY, api)


def test_timeout_recovery(db: sqlite3.Connection) -> None:
    api = Server()
    api.fail = True
    with pytest.raises(httpx.ReadTimeout):
        approved(db, api, APPLY)
    assert not state_for(db, KEY)
    assert "Recovered" in sync(db, KEY, api)
    assert api.writes == 1 and Book(api.data, KEY).total == 2


def test_oauth_refresh(db: sqlite3.Connection) -> None:
    google.save(
        "token.json",
        {
            "client": "fixture",
            "access_token": "expired",
            "refresh_token": "test",
            "expires_at": 0,
        },
    )
    calls = []

    def handle(req: httpx.Request) -> httpx.Response:
        calls.append(req.method)
        if req.method == "POST":
            return httpx.Response(200, json={"access_token": "new", "expires_in": 3600})
        return httpx.Response(401 if len(calls) == 2 else 200, json=fixture_book())

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        assert Book(Google(KEY, client).request(), KEY).total == 1
    assert calls == ["POST", "GET", "POST", "GET"]
    assert google.read("token.json")["refresh_token"] == "test"


def test_formula_and_header_fail_closed(db: sqlite3.Connection) -> None:
    api = Server()
    cells = row(api.data["sheets"][1], 6)
    cells[13].clear()
    with pytest.raises(ValueError, match="formula"):
        sync(db, KEY, api, dry=True, action=APPLY)
    row(api.data["sheets"][1], 4)[2] = literal("Changed")
    with pytest.raises(ValueError, match="headers"):
        sync(db, KEY, api, dry=True)
    assert api.writes == 0


def test_duplicate_ids_and_stale_approval(db: sqlite3.Connection) -> None:
    api = Server()
    sync(db, KEY, api, dry=True)
    code = google.read("preview.json")["token"]
    row(api.data["sheets"][1], 5)[7] = literal("https://example.org/jobs/55")
    with pytest.raises(ValueError, match="dry-run"):
        sync(db, KEY, api, approval=code)
    api.data = fixture_book()
    approved(db, api)
    row(api.data["sheets"][5], 3)[0] = literal(1)
    with pytest.raises(ValueError, match="duplicate"):
        sync(db, KEY, api)


def test_no_blind_retry_after_failed_response(db: sqlite3.Connection) -> None:
    api = Server()
    approved(db, api)
    api.fail = True
    with pytest.raises(httpx.ReadTimeout):
        approved(db, api, APPLY)
    row(api.data["sheets"][1], 6)[11].update(literal("Rejected"))
    with pytest.raises(ValueError, match="Unconfirmed"):
        sync(db, KEY, api)
    assert api.writes == 2
    assert not state_for(db, KEY)["links"]


def test_revoke_and_rate_limit(db: sqlite3.Connection) -> None:
    google.save(
        "token.json",
        {
            "client": "fixture",
            "access_token": "expired",
            "refresh_token": "test",
            "expires_at": 0,
        },
    )
    with (
        httpx.Client(
            transport=httpx.MockTransport(lambda _: httpx.Response(400))
        ) as client,
        pytest.raises(ValueError, match="OAuth"),
    ):
        Google(KEY, client).request()
    with (
        httpx.Client(
            transport=httpx.MockTransport(lambda _: httpx.Response(429))
        ) as client,
        patch.object(Google, "token", return_value="fixture"),
        pytest.raises(ValueError, match="429"),
    ):
        Google(KEY, client).request()


def test_snapshot_never_authorizes(db: sqlite3.Connection) -> None:
    api = Server()
    snapshot = fixture_book()
    assert "Dashboard 1" in sync(db, KEY, None, dry=True, snapshot=snapshot)
    assert not (google.ROOT / "preview.json").exists()
    with pytest.raises(ValueError, match="preview-only"):
        sync(db, KEY, api, snapshot=snapshot)
    with pytest.raises(ValueError, match="Initialize"):
        sync(db, KEY, api, daily_only=True)
    assert api.writes == 0


def test_private_rejection_sync(db: sqlite3.Connection) -> None:
    api = Server()
    approved(db, api)
    storage.track(db, 1, "not_qualified", None, "local only", reason="technical")
    sync(db, KEY, api)
    count = api.writes
    sync(db, KEY, api)
    assert api.writes == count
    cells = row(api.data["sheets"][5], 2)
    assert cells[14]["userEnteredValue"]["stringValue"] == "Dismissed"
    assert "local only" not in str(api.data)
    cells[14] = literal("Interested")
    with pytest.raises(ValueError, match="reconciliation"):
        sync(db, KEY, api)
    assert db.execute("SELECT feedback FROM jobs").fetchone()[0] == "not_qualified"


def test_history_read_only_and_repeat(db: sqlite3.Connection) -> None:
    from job_scout import lifecycle
    from job_scout.sheets.reconcile import reconcile

    values = [46001, "Example", "Research"] + [""] * 12
    values[7] = (
        "https://example.org/search/other\nhttps://example.org/jobs/55?utm_campaign=x"
    )
    values[11] = "Original stage"
    records = {5: values}
    baseline = db.total_changes
    assert "verified 1" in reconcile(db, records, KEY)
    assert db.total_changes == baseline
    reconcile(db, records, KEY, True)
    changes = db.total_changes
    reconcile(db, records, KEY, True)
    assert db.total_changes == changes
    assert lifecycle.historical(db, {1: 1}) == {1}
    assert tuple(
        db.execute("SELECT submitted,stage FROM historical_apps").fetchone()
    ) == (46001, "Original stage")
    assert tuple(db.execute("SELECT feedback,application FROM jobs").fetchone()) == (
        "unseen",
        "none",
    )
    assert not db.execute("SELECT * FROM decisions").fetchall()
    with pytest.raises(ValueError):
        reconcile(db, records, "other", True)
    assert lifecycle.historical(db, {1: 1}) == {1}


def test_ambiguous_tracker_matches(db: sqlite3.Connection) -> None:
    from job_scout.sheets.reconcile import match

    r = [46001, "Example", "Research"] + [""] * 12
    assert match(db, {5: r})[0].status == "hold"
    r[7] = "https://example.org/jobs/55"
    assert all(x.job is None for x in match(db, {5: r, 6: r}))
    r[2] = "Research Director"
    assert match(db, {5: r})[0].status == "hold"
    r[1] = "Other employer"
    assert match(db, {5: r})[0].job is None


def test_multiple_links_prevent_duplicate_application(db: sqlite3.Connection) -> None:
    api = Server()
    row(api.data["sheets"][1], 5)[7] = literal(
        "https://example.org/other\nhttps://example.org/jobs/55"
    )
    with pytest.raises(ValueError, match="existing"):
        sync(db, KEY, api, dry=True, action=APPLY)
    assert api.writes == 0


@pytest.mark.parametrize(
    ("note", "reason"),
    [
        (
            "Requires too much senior-level software engineering experience.",
            "seniority",
        ),
        ("Strong technical match, but contractor position.", "employment_type"),
        ("Not enough experience in semiconductor materials.", "technical"),
        ("Good fit, but employer does not sponsor visas.", "work_authorization"),
        ("Not interested in this type of role.", "preference"),
        ("Student-only recruitment", "eligibility"),
        ("  Unclear.\nReview this.  ", "other"),
        ("", None),
    ],
)
def test_lead_feedback(db: sqlite3.Connection, note: str, reason: str | None) -> None:
    api = Server()
    approved(db, api)
    tab_data = api.data["sheets"][5]
    assert row(tab_data, 1)[16] == literal("Feedback / Rejection Reason")
    cells = row(tab_data, 2)
    cells[14] = literal("Dismissed")
    cells[16] = literal(note)
    sync(db, KEY, api, dry=True)
    assert not db.execute("SELECT * FROM decisions").fetchall()
    sync(db, KEY, api, daily_only=True)
    count = api.writes
    sync(db, KEY, api, daily_only=True)
    assert api.writes == count
    assert [
        tuple(r)
        for r in db.execute("SELECT job,action,reason,note,origin FROM decisions")
    ] == [(1, "dismissed", reason, note or None, "sheets")]
    assert cells[14] == literal("Dismissed") and cells[16] == literal(note)
    cells[16] = literal("Needs a visa")
    sync(db, KEY, api)
    cells[16] = {}
    sync(db, KEY, api)
    assert [r[0] for r in db.execute("SELECT note FROM decisions ORDER BY id")] == [
        note or None,
        "Needs a visa",
    ]


def test_comment_only_and_orphan(db: sqlite3.Connection) -> None:
    api = Server()
    approved(db, api)
    leads = api.data["sheets"][5]
    cells = row(leads, 2)
    cells[16] = literal("Strong fit, but contract")
    sync(db, KEY, api)
    sync(db, KEY, api)
    assert db.execute("SELECT feedback FROM jobs").fetchone()[0] == "unseen"
    assert not db.execute("SELECT * FROM decisions").fetchall()
    assert (
        db.execute(
            "SELECT count(*) FROM events WHERE kind='sheets note/employment_type'"
        ).fetchone()[0]
        == 1
    )
    row(leads, 3)[16] = literal("Misplaced")
    with pytest.raises(ValueError, match="lead ID"):
        sync(db, KEY, api)


def test_applied_details_later(db: sqlite3.Connection) -> None:
    api = Server()
    approved(db, api)
    cells = row(api.data["sheets"][5], 2)
    cells[14] = literal("Applied")
    cells[16] = literal("Great fit")
    sync(db, KEY, api)
    approved(db, api, APPLY)
    sync(db, KEY, api)
    assert Book(api.data, KEY).total == 2
    assert db.execute("SELECT count(*) FROM submission_events").fetchone()[0] == 1
    assert cells[16] == literal("Great fit")
    cells[14] = literal("New")
    with pytest.raises(ValueError, match="reconciliation"):
        sync(db, KEY, api)
    assert cells[14] == literal("New")


def test_legacy_sheet_and_manual_status_conflict(db: sqlite3.Connection) -> None:
    api = Server()
    approved(db, api)
    leads = api.data["sheets"][5]
    row(leads, 1)[16] = {}
    leads["properties"]["gridProperties"]["columnCount"] = 16
    cells = row(leads, 2)
    cells[14] = literal("Interested")
    sync(db, KEY, api)
    assert not row(leads, 1)[16]
    storage.track(db, 1, "dismissed", None, None)
    with pytest.raises(ValueError, match="conflicts with local"):
        sync(db, KEY, api)
    assert cells[14] == literal("Interested")


def test_feedback_write_recovery(db: sqlite3.Connection) -> None:
    api = Server()
    approved(db, api)
    cells = row(api.data["sheets"][5], 2)
    cells[14] = literal("Dismissed")
    cells[16] = literal("Contractor")
    api.fail = True
    with pytest.raises(httpx.ReadTimeout):
        sync(db, KEY, api)
    api.fail = False
    cells[16] = literal("Changed during recovery")
    with pytest.raises(ValueError, match="Unconfirmed write"):
        sync(db, KEY, api)
    assert not db.execute("SELECT * FROM decisions").fetchall()
    cells[16] = literal("Contractor")
    sync(db, KEY, api)
    sync(db, KEY, api)
    assert [tuple(r) for r in db.execute("SELECT note,reason FROM decisions")] == [
        ("Contractor", "employment_type")
    ]


def test_queue_links() -> None:
    from job_scout.sheets.availability import classify

    j = JobPosting(
        "greenhouse",
        "example",
        "55",
        "Example",
        "Research",
        "https://example.org/jobs/55",
        "Boston",
    )
    for code in (0, 403, 429, 503):
        assert (
            classify(j, j.url, STAMP, True, None, 3, code).state
            == "Temporarily unavailable"
        )
    assert classify(j, j.url, STAMP, True, None, 0, 404).state == "Inconclusive"
    assert classify(j, j.url, STAMP, True, None, 1, 404).state == "Confirmed closed"
    assert not classify(j, j.url, STAMP, True, j.url, 0, 302, j.url + "1", 200).active
    assert classify(j, j.url, STAMP, True, j.url, 0, 302, j.url + "/apply", 200).active


def test_queue_history(db: sqlite3.Connection) -> None:
    from job_scout.sheets.availability import Check
    from job_scout.sheets.rolling import lead_ids, prepare
    from job_scout.sheets.sync import state_for
    from job_scout.sheets.workbook import Book

    api = Server()
    approved(db, api)
    book = Book(api.data, KEY)
    checks = {1: Check("Active", "https://example.org/jobs/55", STAMP, "ok")}
    pool = {1: ["Research", "Confirm scope"]}
    plan = prepare(db, book, state_for(db, KEY), checks, pool, STAMP)
    assert plan.state["rolling"]["1"][1] == "Apply today"
    api.request(plan.requests)
    book = Book(api.data, KEY)
    assert not prepare(db, book, plan.state, checks, {}, STAMP).requests
    row(api.data["sheets"][5], lead_ids(book)[1])[14]["userEnteredValue"] = {
        "stringValue": "Applied"
    }
    change = prepare(db, Book(api.data, KEY), plan.state, checks, pool, STAMP)
    assert change.state["rolling"]["1"][1] == "Archived"
    assert not change.added
