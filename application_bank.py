"""Local application history. Read-only browsing and explicit, transactional saves."""

import re
import sqlite3
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from urllib.parse import quote, urlsplit
from uuid import uuid4
from zoneinfo import ZoneInfo

DATABASE = Path(__file__).resolve().parent / "private/web/applications.sqlite3"
COLUMNS = (
    "Company",
    "Position",
    "Location",
    "Job URL",
    "Date Applied",
    "CV Used",
    "Stage",
)
Record = tuple[str, str, str, str, str, str, str]
CV_LABELS = {
    "CV-QUANT-01": "Quant",
    "CV-ML-01": "ML",
    "CV-RESEARCH-01": "Research",
    "CV-DS-01": "Data Science",
    "CV-GENERAL-01": "General",
}
COUNTRIES = {"USA", "UK", "Canada", "France", "Germany", "Japan", "Australia"}
US_STATE_CODES = (
    "AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO "
    "MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY"
)
US_STATES = set(US_STATE_CODES.split())
SCHEMA = """CREATE TABLE IF NOT EXISTS applications (
    identity TEXT PRIMARY KEY NOT NULL, company TEXT NOT NULL, position TEXT NOT NULL,
    location TEXT NOT NULL, job_url TEXT NOT NULL, applied TEXT NOT NULL,
    cv TEXT NOT NULL, stage TEXT NOT NULL, UNIQUE(company,position,applied,job_url)
)"""


STAGES = ("Applied", "Online Assessment", "Interview", "Offer", "Rejected", "Withdrawn")


class PossibleDuplicate(ValueError):
    """The user must confirm a distinct repeat application."""


def _validate_details(company: str, position: str, applied: date | None) -> str:
    if not company or not position or type(applied) is not date:
        raise ValueError("Company, Position and Date Applied are required.")
    if applied > date.today():
        raise ValueError("Date Applied cannot be in the future.")
    return applied.isoformat()


def _validate_url(url: str) -> None:
    if url:
        try:
            parts = urlsplit(url)
            valid = (
                parts.scheme in {"http", "https"} and parts.hostname and parts.port != 0
            )
        except ValueError:
            valid = False
        if not valid or any(c.isspace() for c in url):
            raise ValueError(
                "Enter a valid http:// or https:// job URL or leave it blank."
            )


def _normalize(text: str) -> str:
    return " ".join(text.casefold().split())


def update_application(
    path: Path,
    identity: str,
    original: Record,
    company: str,
    position: str,
    location: str,
    url: str,
    applied: date | None,
    cv: str | None,
) -> bool:
    """Update only metadata, guarding against stale dialogs and archived records."""
    day = _validate_details(company.strip(), position.strip(), applied)
    if cv and cv != original[5] and cv not in CV_LABELS:
        raise ValueError("Choose a listed CV or leave CV Used blank.")
    company, position, location, url = (
        text if text == old else text.strip()
        for text, old in zip(
            (company, position, location, url), original[:4], strict=True
        )
    )
    if url != original[3]:
        for link in url.splitlines():
            _validate_url(link.strip())
    values = (company, position, location, url, day, cv or "")
    with (
        closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=3)) as db,
        db,
    ):
        db.execute("BEGIN IMMEDIATE")
        if _archived(db, identity):
            raise ValueError("This application has been removed from the tracker.")
        row = db.execute(
            "SELECT company,position,location,job_url,applied,cv FROM applications WHERE identity=?",
            (identity,),
        ).fetchone()
        if row != original[:6]:
            raise ValueError(
                "Application details changed. Reopen the application before saving."
            )
        if row == values:
            return False
        for employer, role, links in db.execute(
            "SELECT company,position,job_url FROM applications WHERE applied=? AND identity<>?",
            (day, identity),
        ):
            if (
                _normalize(company) == _normalize(employer)
                and _normalize(position) == _normalize(role)
                and (url == links or set(url.split()).intersection(links.split()))
            ):
                raise ValueError(
                    "This application already exists. Check the date and job URL."
                )
        db.execute(
            "UPDATE applications SET company=?,position=?,location=?,job_url=?,applied=?,cv=? WHERE identity=?",
            (*values, identity),
        )
        return True


def save_application(
    path: Path,
    company: str,
    position: str,
    location: str,
    url: str,
    applied: date | None,
    cv_label: str | None,
    stage: str,
    *,
    confirmed: bool = False,
) -> None:
    """Validate and insert one submitted application without replacing history."""
    record = application_record(
        company, position, location, url, applied, cv_label, stage
    )
    with (
        closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=3)) as db,
        db,
    ):
        db.execute("BEGIN IMMEDIATE")
        insert_application(db, record, confirmed=confirmed)


def application_record(
    company: str,
    position: str,
    location: str,
    url: str,
    applied: date | None,
    cv_label: str | None,
    stage: str,
) -> Record:
    company, position, location, url = (
        v.strip() for v in (company, position, location, url)
    )
    day = _validate_details(company, position, applied)
    _validate_url(url)
    identifiers = {label: code for code, label in CV_LABELS.items()}
    if stage not in STAGES or (cv_label and cv_label not in identifiers):
        raise ValueError("Choose a listed CV and stage or leave CV Used blank.")
    cv = identifiers[cv_label] if cv_label else ""
    return (company, position, location, url, day, cv, stage)


def insert_application(
    db: sqlite3.Connection, record: Record, *, confirmed: bool
) -> str:
    """Insert inside the caller's transaction and return the new stable identity."""
    company, position, _, url, day, _, _ = record
    possible = False
    for employer, role, links, submitted in db.execute(
        "SELECT company,position,job_url,applied FROM applications"
    ):
        same_role = _normalize(company) == _normalize(employer) and _normalize(
            position
        ) == _normalize(role)
        same_link = bool(url and url in links.split())
        if same_role and submitted == day and (same_link or url == links):
            raise ValueError(
                "This application already exists. Check the date and job URL."
            )
        possible |= same_role or same_link
    if possible and not confirmed:
        raise PossibleDuplicate(
            "A similar application exists. Click Save again only if this is a separate submission."
        )
    identity = uuid4().hex
    inserted = db.execute(
        "INSERT INTO applications (identity,company,position,location,job_url,applied,cv,stage) VALUES (?,?,?,?,?,?,?,?)",
        (identity, *record),
    )
    if inserted.rowcount != 1:
        raise sqlite3.IntegrityError("Application insert failed")
    return identity


def import_snapshot(source: Path, target: Path) -> int:
    """Load a private connector export once. Abort on ambiguous or changed rows."""
    import json

    from job_scout.sheets.plan import digest
    from job_scout.sheets.workbook import APPS, EPOCH, HEADERS, Tab

    data = json.loads(source.read_text())
    tabs = {tab.name: tab for tab in map(Tab, data["sheets"])}
    tab = tabs[APPS]
    tab.expect(4, HEADERS)
    expected = tabs["Dashboard"].cell(4, 1)["effectiveValue"]["numberValue"]
    records: dict[str, Record] = {}
    for n in range(5, tab.size + 1):
        row = tab.row(n, 15)
        if not any(v != "" for i, v in enumerate(row) if i != 13):
            continue
        if not isinstance(row[0], int) or not row[1] or not row[2]:
            raise ValueError(f"Incomplete application at row {n}")
        row[7] = tab.cell(n, 7).get("hyperlink") or row[7]
        identity = digest([row[i] for i in (0, 1, 2, 7, 9)])
        if identity in records:
            raise ValueError(f"Duplicate identity at row {n}")
        records[identity] = (
            row[1],
            row[2],
            row[4],
            row[7],
            (EPOCH + timedelta(days=row[0])).isoformat(),
            str(row[9]),
            row[11],
        )
    if not records or len(records) != expected:
        raise ValueError("Tracker count mismatch")
    with closing(sqlite3.connect(target)) as db, db:
        db.execute(SCHEMA)
        before = dict_rows(db)
        if any(records.get(k) != v for k, v in before.items()):
            raise ValueError(
                "Existing application changed or missing. Review before replacing."
            )
        db.executemany(
            "INSERT INTO applications VALUES (?,?,?,?,?,?,?,?)",
            ((k, *v) for k, v in records.items() if k not in before),
        )
        if dict_rows(db) != records:
            raise ValueError("Snapshot verification failed")
        return len(records) - len(before)


def dict_rows(db: sqlite3.Connection) -> dict[str, Record]:
    return {r[0]: r[1:] for r in db.execute("SELECT * FROM applications")}


def archive_application(path: Path, identity: str) -> bool:
    """Mark one application as removed, retaining the full original record."""
    with (
        closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=3)) as db,
        db,
    ):
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS archived_applications (
            identity TEXT PRIMARY KEY NOT NULL REFERENCES applications(identity),
            archived_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )""")
        result = db.execute(
            """INSERT INTO archived_applications(identity)
            SELECT identity FROM applications WHERE identity=?
            ON CONFLICT(identity) DO NOTHING""",
            (identity,),
        )
        return result.rowcount == 1


def visible_applications(path: Path = DATABASE) -> dict[str, Record]:
    """Read visible records in display order, including pre-archive databases."""
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        query = "SELECT identity,company,position,location,job_url,applied,cv,stage FROM applications"
        if db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='archived_applications'"
        ).fetchone():
            query += (
                " WHERE identity NOT IN (SELECT identity FROM archived_applications)"
            )
        query += " ORDER BY applied DESC,company,position,identity"
        return {r[0]: r[1:] for r in db.execute(query)}


def history(path: Path = DATABASE) -> list[Record]:
    return list(visible_applications(path).values())


def location_label(value: str) -> str:
    """Format explicit location components without guessing from a city name."""
    value = value.strip()
    if value == "N/A":
        return ""
    if value in US_STATES:
        return f"Unspecified city, {value}, USA"
    if value in COUNTRIES:
        return f"Unspecified city, {value}"
    parts = re.split(r"\s*[/,]\s*", value)
    if len(parts) == 2 and all(parts):
        city, region = parts
        if region in US_STATES:
            if city == "New York City" and region == "NY":
                city = "New York"
            return f"{city}, {region}, USA"
        if region in COUNTRIES:
            return f"{city}, {region}"
    return value


def plain(value: str) -> str:
    return re.sub(r"([\\`*_{}\[\]()<>#!|~$])", r"\\\1", value)


def display(row: Record) -> dict[str, str]:
    """Escape tracker text for Streamlit Markdown and expose only explicit web URLs."""
    company, position, location, raw, applied, cv, stage = row
    links = re.findall(r"https?://[^\s<>]+", raw)

    def link(i: int, url: str) -> str:
        label = "Open" if len(links) == 1 else f"Link {i}"
        return f"[{label}]({quote(url, safe=':/?#@!$&*+,;=%-._~')})"

    return dict(
        zip(
            COLUMNS,
            (
                plain(company),
                plain(position),
                "  \n".join(
                    plain(location_label(line)) for line in location.splitlines()
                ),
                " · ".join(link(i, url) for i, url in enumerate(links, 1)),
                date.fromisoformat(applied).isoformat() if applied else "",
                plain(CV_LABELS.get(cv, cv)),
                plain(stage),
            ),
            strict=True,
        )
    )


EDIT_STAGES = (
    "Applied",
    "HR Screening",
    "Online Assessment",
    "Technical Interview",
    "Final Interview",
    "Offer",
    "Rejected",
    "Withdrawn",
)
# Preserve the original generic Interview stage without assigning a subtype.
ACTIVE_STAGES = {
    "Applied",
    "HR Screening",
    "Online Assessment",
    "Interview",
    "Technical Interview",
    "Final Interview",
}


def _archived(db: sqlite3.Connection, identity: str) -> bool:
    return bool(
        db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='archived_applications'"
        ).fetchone()
        and db.execute(
            "SELECT 1 FROM archived_applications WHERE identity=?", (identity,)
        ).fetchone()
    )


def update_stage(path: Path, identity: str, expected: str, stage: str | None) -> bool:
    """Record an explicit transition atomically, rejecting stale dialog edits."""
    with (
        closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=3)) as db,
        db,
    ):
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            "SELECT stage FROM applications WHERE identity=?", (identity,)
        ).fetchone()
        if row is None:
            raise ValueError("Application no longer exists.")
        if _archived(db, identity):
            raise ValueError("This application has been removed from the tracker.")
        current = row[0]
        if stage == current:
            return False
        if stage not in EDIT_STAGES:
            raise ValueError("Choose a valid new stage.")
        if current != expected:
            raise ValueError(
                "The stage has changed. Reopen this application before saving."
            )
        db.execute("""CREATE TABLE IF NOT EXISTS stage_history (
            id INTEGER PRIMARY KEY,
            identity TEXT NOT NULL REFERENCES applications(identity),
            previous_stage TEXT NOT NULL,
            new_stage TEXT NOT NULL,
            recorded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )""")
        db.execute(
            "UPDATE applications SET stage=? WHERE identity=?", (stage, identity)
        )
        db.execute(
            "INSERT INTO stage_history(identity,previous_stage,new_stage) VALUES(?,?,?)",
            (identity, current, stage),
        )
        return True


def group_applications(
    records: list[Record],
) -> tuple[list[Record], list[Record], list[Record]]:
    """Partition the newest-first history without changing its order."""
    active: list[Record] = []
    rejected: list[Record] = []
    other: list[Record] = []
    for record in records:
        stage = record[-1]
        if stage in ACTIVE_STAGES:
            active.append(record)
        elif stage == "Rejected":
            rejected.append(record)
        else:
            other.append(record)
    return active, rejected, other


def entry(row: Record) -> tuple[str, str]:
    """Group active stages only in the summary, keeping the full stage in details."""
    fields = display(row)
    stage = fields["Stage"]
    if stage in ACTIVE_STAGES:
        status = ":green-badge[✓ Active]"
    elif stage == "Rejected":
        status = ":red-badge[✕ Rejected]"
    elif stage == "Offer":
        status = ":blue-badge[★ Offer]"
    else:
        status = f":gray-badge[{stage}]" if stage else ""
    summary = f"**{fields['Position']}**\n*{fields['Company']}*"
    if status:
        summary += f" {status}"
    order = ("Position", "Company", *COLUMNS[2:])
    details = "  \n".join(f"**{name}:** {fields[name]}" for name in order)
    return summary, details


StageEvent = tuple[str, str, str]


def stage_events(path: Path, visible: dict[str, Record]) -> dict[str, list[StageEvent]]:
    """Read transitions once per page, including databases predating stage edits."""
    result: dict[str, list[StageEvent]] = {}
    if not visible:
        return result
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        if db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='stage_history'"
        ).fetchone():
            for identity, previous, new, timestamp in db.execute(
                "SELECT identity,previous_stage,new_stage,recorded_at FROM stage_history "
                "ORDER BY recorded_at,id"
            ):
                if identity in visible:
                    result.setdefault(identity, []).append((previous, new, timestamp))
    return result


def progress_date(value: str | None) -> str:
    """SQLite CURRENT_TIMESTAMP is UTC. Calendar-only dates have no timezone."""
    if not value:
        return "Date unknown"
    try:
        day = date.fromisoformat(value)
    except ValueError:
        instant = datetime.fromisoformat(value)
        if instant.tzinfo is None:
            instant = instant.replace(tzinfo=UTC)
        day = instant.astimezone(ZoneInfo("America/Chicago")).date()
    return f"{day:%b} {day.day}, {day.year}"


def application_progress(
    record: Record, events: list[StageEvent]
) -> list[tuple[str, str]]:
    """Return stage labels and local dates without changing the source events."""
    applied, current = record[4], record[6]
    rows: list[tuple[str, str]] = []

    def point(stage: str, when: str, snapshot: str = "") -> None:
        icon = {
            "Rejected": ":red[✕]",
            "Offer": ":blue[★]",
            "Withdrawn": ":gray[−]",
        }.get(stage, ":green[✓]" if stage in ACTIVE_STAGES else ":gray[•]")
        label = plain(stage) if stage else "Unknown stage"
        suffix = f" · *{snapshot}*" if snapshot else ""
        rows.append((f"{icon} **{label}**{suffix}", progress_date(when)))

    initial = events[0][0] if events else current
    if applied:
        point("Applied", applied)
    if initial != "Applied" or not applied:
        point(initial, "", "Prior snapshot" if events else "Current snapshot")
    for _, stage, timestamp in events:
        point(stage, timestamp)
    if events and events[-1][1] != current:
        point(current, "", "Current snapshot")
    return rows


def application_locations(value: str) -> set[str]:
    """Match any listed location using the card's display vocabulary."""
    return {name for line in value.splitlines() if (name := location_label(line))} or {
        "Unspecified location"
    }


def filter_applications(
    records: list[Record],
    query: str = "",
    stage: str | None = None,
    cv: str | None = None,
    location: str | None = None,
) -> list[Record]:
    """Keep the original records and their order for card actions."""
    term = query.strip().casefold()
    return [
        row
        for row in records
        if (term in row[0].casefold() or term in row[1].casefold())
        and (stage is None or row[6] == stage)
        and (cv is None or row[5] == cv)
        and (location is None or location in application_locations(row[2]))
    ]
