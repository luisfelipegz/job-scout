"""Private Web leads of the Job Scout Leads sheet."""

import hashlib
import json
import sqlite3
import subprocess
from contextlib import closing
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import web_shadow
from application_bank import (
    CV_LABELS,
    DATABASE,
    _validate_url,
    application_record,
    display,
    insert_application,
    plain,
    visible_applications,
)

if TYPE_CHECKING:
    from job_scout.posting_identity import role, urls
else:
    # Streamlit runs from the checkout without installing the Legacy package.
    from src.job_scout.posting_identity import role, urls

LEADS = DATABASE.with_name("leads.sqlite3")
Lead = dict[str, str]
HEADERS = [
    "Job Scout ID",
    "First discovered",
    "Employer",
    "Job title",
    "Career category",
    "Location",
    "Technical fit",
    "Application priority",
    "Queue",
    "Original publication",
    "Age (days)",
    "Date confidence",
    "Urgency",
    "Application URL",
    "Lead status",
    "Last synchronized",
    "Feedback / Rejection Reason",
    "Daily rank",
    "Application queue",
    "Suggested CV",
    "Qualification check",
    "Link verification",
    "Checked UTC",
    "Archive reason",
    "Archived UTC",
    "Previous queue",
]


def import_leads(source: Path, target: Path, legacy: Path) -> int:
    """Import formatted values once. Stop on drift instead of replacing manual data."""
    headers, *rows = json.loads(source.read_text())
    if headers != HEADERS or not rows:
        raise ValueError("Expected the complete Job Scout Leads export.")
    with closing(sqlite3.connect(legacy.as_uri() + "?mode=ro", uri=True)) as db:
        (state,) = db.execute("SELECT state FROM sheet_sync").fetchall()
        links = json.loads(state[0])["links"]
    incoming: dict[int, tuple[str, str | None]] = {}
    for row in rows:
        lead = dict(zip(headers, row, strict=True))
        key = lead["Job Scout ID"]
        if not key or not key.isdecimal() or int(key) in incoming:
            raise ValueError("Missing or duplicate Job Scout ID.")
        ref = json.dumps(links[key], sort_keys=True) if key in links else None
        incoming[int(key)] = (json.dumps(lead, sort_keys=True), ref)

    with closing(sqlite3.connect(target)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS leads (
            job_id INTEGER PRIMARY KEY, fields TEXT NOT NULL, application_ref TEXT)""")
        existing = {
            key: (data, ref) for key, data, ref in db.execute("SELECT * FROM leads")
        }
        if existing.items() - incoming.items():
            raise ValueError("Snapshot differs. Reconcile before replacing any lead.")
        new = incoming.keys() - existing.keys()
        db.executemany(
            "INSERT INTO leads VALUES(?,?,?)", ((k, *incoming[k]) for k in new)
        )
        return len(new)


def is_archived(lead: Lead) -> bool:
    return bool(
        lead["Application queue"].strip() == "Archived"
        or lead["Archived UTC"]
        or lead["Archive reason"]
        or lead["Lead status"].strip() == "Archived"
    )


@dataclass
class Submissions:
    links: set[str] = field(default_factory=set)
    roles: set[tuple[str, str]] = field(default_factory=set)

    @classmethod
    def load(cls, path: Path) -> "Submissions":
        index = cls()
        for company, title, _, links, day, _, stage in visible_applications(
            path.resolve()
        ).values():
            if stage.strip().casefold() in {
                "draft",
                "planned",
                "not submitted",
                "not applied",
            } or not (day or stage.strip()):
                continue
            index.links.update(urls(links))
            if pair := role(company, title):
                index.roles.add(pair)
        return index

    def matches(self, company: str, title: str, keys: set[str]) -> bool:
        return bool(keys & self.links) or role(company, title) in self.roles


def _history(path: Path, applications: Path | None) -> Submissions:
    # Isolated lead-only snapshots must never fall back to the user's live history.
    sibling = path.with_name(DATABASE.name)
    if applications is None and path != LEADS and not sibling.exists():
        return Submissions()
    return Submissions.load(applications or sibling)


def _current_cards(raw: str) -> list[dict[str, Any]]:
    cards = list(json.loads(raw).values())
    return [c for c in cards if c.get("parser", 0) >= 4] or cards


def _observations(db: sqlite3.Connection) -> dict[str, set[tuple[str, str]]]:
    """Only compare complete identities. A later parser can contradict an old card."""
    if not db.execute(
        "SELECT 1 FROM sqlite_master WHERE name='gmail_postings'"
    ).fetchone():
        return {}
    return {
        key: {
            pair
            for c in _current_cards(raw)
            if (pair := role(c.get("employer", ""), c.get("title", "")))
        }
        for key, raw in db.execute("SELECT posting_key,evidence FROM gmail_postings")
    }


def _disputed(
    row: Lead, keys: set[str], observations: dict[str, set[tuple[str, str]]]
) -> bool:
    if row.get("Evaluation") != "preliminary" or not row.get("Alert defaults"):
        return False
    original = json.loads(row["Alert defaults"])
    pair = role(row["Employer"], row["Job title"])
    # Respect manually corrected identities.
    return bool(
        pair
        and pair == role(*original[:2])
        and any(observations.get(k, set()) - {pair} for k in keys)
    )


def _strength(row: Lead) -> tuple[bool, bool, bool, bool]:
    body = row.get("Original description", "")
    verified = bool(body) and hashlib.sha256(body.encode()).hexdigest() == row.get(
        "Description SHA-256"
    )
    return (
        verified,
        row.get("Evaluation") != "preliminary",
        bool(row.get("Web queue")),
        bool(row.get("Fit rating")),
    )


def archive_origin(row: Lead) -> str:
    """Only explicit decisions establish a cross-source block."""
    reason = row.get("Archive reason", "")
    if (
        reason in {"Applied", "Application history"}
        or row.get("Lead status") == "Applied"
    ):
        return "application"
    if reason in {"Not interested", "Dismissed by reviewer"} or (
        reason == "Other"
        and row.get("Archived UTC")
        and row.get("Application queue") != "Archived"
    ):
        return "manual"
    if reason in {"Confirmed closed", "Temporarily unavailable", "Expired"}:
        return "automatic"
    return "unknown"


def protections(db: sqlite3.Connection, history: Submissions) -> Submissions:
    protected = Submissions(history.links.copy(), history.roles.copy())
    for (raw,) in db.execute("SELECT fields FROM leads"):
        row = _values(json.loads(raw))
        if is_archived(row) and archive_origin(row) in {"manual", "application"}:
            protected.links.update(_posting_keys(row))
            if pair := role(row["Employer"], row["Job title"]):
                protected.roles.add(pair)
    return protected


def selection(db: sqlite3.Connection, history: Submissions) -> list[tuple[str, Lead]]:
    """Project visible roles without merging or rewriting any underlying records."""
    history = protections(db, history)
    observations = _observations(db)
    rows: list[tuple[str, Lead]] = []
    winners: dict[tuple[str, str], int] = {}
    for raw, ref in db.execute(
        "SELECT fields,application_ref FROM leads ORDER BY rowid"
    ):
        row = _values(json.loads(raw))
        group = (
            "Archived"
            if is_archived(row)
            else "Other"
            if ref
            else lead_group(row) or "Other"
        )
        if group in ("Priority", "Review"):
            company, title = row["Employer"], row.get("Job title", "")
            keys = urls(row.get("Application URL", "")) | set(
                json.loads(row.get("Source keys") or "[]")
            )
            if (
                row.get("Alert hold")
                or history.matches(company, title, keys)
                or _disputed(row, keys, observations)
            ):
                group = "Other"
            elif pair := role(company, title):
                if pair in winners:
                    i = winners[pair]
                    _, prior = rows[i]
                    sources = set(
                        prior.get(
                            "_display_sources", prior.get("Discovery sources", "")
                        ).split()
                    ) | set(row.get("Discovery sources", "").split())
                    if _strength(row) > _strength(prior):
                        rows[i] = ("Other", prior)
                        winners[pair] = len(rows)
                        winner = row
                    else:
                        group = "Other"
                        winner = prior
                    winner["_display_sources"] = " ".join(sorted(sources))
                else:
                    winners[pair] = len(rows)
        rows.append((group, row))
    return rows


def lead_overview(
    path: Path, applications: Path | None = None
) -> list[tuple[str, str, str]]:
    history = _history(path, applications)
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        return [
            (group, row["Employer"], row["Location"])
            for group, row in selection(db, history)
        ]


def lead_group(lead: Lead) -> str | None:
    tiers = {
        "Apply today": "Priority",
        "High priority": "Priority",
        "Worth reviewing": "Review",
    }
    queue = lead["Application queue"].strip()
    status = lead["Lead status"].strip()
    if (
        lead.get("Duplicate of")
        or lead.get("Enrichment excluded")
        or is_archived(lead)
        or status in {"Applied", "Dismissed"}
    ):
        return None
    group = (
        tiers.get(queue, "Unclassified")
        if status in {"New", "Interested", "Revisit"}
        else "Unclassified"
    )
    override = lead.get("Web queue")
    return override if override in ("Priority", "Review") else group


def suggested_cv(lead: Lead) -> str:
    cv = lead["Suggested CV"]
    cv = {
        "Quantitative Research": "Quant",
        "Machine Learning": "ML",
        "Research Scientist": "Research",
    }.get(cv, cv)
    return CV_LABELS.get(cv, cv)


def update_lead(
    path: Path,
    original: Lead,
    *,
    company: str,
    position: str,
    location: str,
    url: str,
    cv: str,
    group: str,
    notes: str,
    concerns: str,
) -> bool:
    """Update a single active lead without changing imported queue or disposition."""
    if not company.strip() or not position.strip():
        raise ValueError("Company and Position are required.")
    if group not in ("Priority", "Review"):
        raise ValueError("Choose Priority or Review.")
    if url != original["Application URL"]:
        _validate_url(url.strip())
    changes = {
        "Employer": company.strip(),
        "Job title": position.strip(),
        "Location": location,
        "Application URL": url.strip(),
        "Notes": notes,
        "Qualification check": concerns,
    }
    if cv != suggested_cv(original):
        if cv and cv not in CV_LABELS.values():
            raise ValueError("Choose a listed CV.")
        changes["Suggested CV"] = cv
    if group != lead_group(original):
        changes["Web queue"] = group
    return _save_fields(path, original, changes)


RATINGS = ("3/3 Strong Fit", "2/3 Worth Reviewing", "1/3 Skip")
FEEDBACK = "Feedback / Rejection Reason"


def save_feedback(
    path: Path, original: Lead, rating: str | None, explanation: str
) -> bool:
    """Keep original free text when a reviewer first replaces a legacy note."""
    if rating is None or rating not in RATINGS:
        raise ValueError("Choose a fit rating.")
    changes = {"Fit rating": rating, FEEDBACK: explanation}
    if original[FEEDBACK] and not original.get("Fit rating"):
        changes["Original feedback"] = original[FEEDBACK]
    return _save_fields(path, original, changes)


def feedback_text(lead: Lead) -> str:
    rating = lead.get("Fit rating", "")
    note = lead[FEEDBACK]
    original = lead.get("Original feedback", "")
    lines = [plain(value) for value in (rating, note) if value]
    if original and original != note:
        lines.append(f"**Original feedback:** {plain(original)}")
    return "  \n".join(lines)


ARCHIVE_REASONS = ("Applied", "Not interested", "Other")


def archive_lead(path: Path, original: Lead, reason: str | None) -> None:
    """Hide an active lead without replacing its queue, feedback or application link."""
    if reason not in ARCHIVE_REASONS or reason is None:
        raise ValueError("Choose an archive reason.")
    _save_fields(path, original, _archive_fields(reason))


def _archive_fields(reason: str) -> Lead:
    return {
        "Archive reason": reason,
        "Archived UTC": datetime.now(UTC).isoformat(timespec="seconds"),
    }


def _posting_keys(lead: Lead) -> set[str]:
    keys = urls(lead["Application URL"]) | set(
        json.loads(lead.get("Source keys", "[]"))
    )
    source = [lead.get(k) for k in ("Source", "Source board ID", "Source job ID")]
    if all(source):
        keys.add(json.dumps(source))
    return keys


def apply_lead(
    applications: Path,
    leads: Path,
    original: Lead,
    company: str,
    position: str,
    location: str,
    url: str,
    applied: date | None,
    cv_label: str | None,
    stage: str,
    *,
    submitted: bool,
    rating: str | None,
    explanation: str,
    confirmed: bool = False,
) -> str:
    """Record an external submission and its feedback in one SQLite transaction."""
    if not submitted:
        raise ValueError("Confirm that you submitted the employer application first.")
    record = application_record(
        company, position, location, url, applied, cv_label, stage
    )
    changes = _archive_fields("Applied")
    if original.get("Fit rating") not in RATINGS:
        if rating not in RATINGS or rating is None:
            raise ValueError("Choose a fit rating.")
        if original.get("Fit rating"):
            raise ValueError("Review the existing rating in My Feedback first.")
        changes["Fit rating"] = rating
        if explanation.strip():
            changes[FEEDBACK] = "\n".join(
                filter(None, (original[FEEDBACK], explanation.strip()))
            )
    key = int(original["Job Scout ID"])
    with (
        closing(
            sqlite3.connect(applications.as_uri() + "?mode=rw", uri=True, timeout=3)
        ) as db,
        db,
    ):
        db.execute("ATTACH DATABASE ? AS discovery", (leads.as_uri() + "?mode=rw",))
        db.execute("BEGIN IMMEDIATE")
        # SQLite's atomic multi-file commit requires on-disk rollback journals.
        for schema in ("main", "discovery"):
            if db.execute(f"PRAGMA {schema}.journal_mode").fetchone()[0] not in (
                "delete",
                "persist",
                "truncate",
            ):
                raise ValueError(
                    "Cannot safely save across these database journal modes."
                )
        row = db.execute(
            "SELECT fields,application_ref FROM discovery.leads WHERE job_id=?", (key,)
        ).fetchone()
        if not row or row[1] or lead_group(original) not in ("Priority", "Review"):
            raise ValueError("Lead unavailable or already linked to an application.")
        stored = json.loads(row[0])
        if _values(stored) != {
            k: v for k, v in original.items() if k != "_display_sources"
        }:
            raise ValueError("This lead has changed. Reopen it before saving.")
        keys = _posting_keys(original) | urls(url)
        if any(
            keys & urls(links)
            for (links,) in db.execute("SELECT job_url FROM applications")
        ) or any(
            keys & _posting_keys(_values(json.loads(raw)))
            for (raw,) in db.execute(
                "SELECT fields FROM discovery.leads WHERE application_ref IS NOT NULL AND application_ref != ''"
            )
        ):
            raise ValueError("This posting is already associated with an application.")
        identity = insert_application(db, record, confirmed=confirmed)
        stored.update(changes)
        updated = db.execute(
            "UPDATE discovery.leads SET fields=?,application_ref=? WHERE job_id=?",
            (
                json.dumps(stored, sort_keys=True),
                json.dumps({"identity": identity}),
                key,
            ),
        )
        if updated.rowcount != 1:
            raise sqlite3.IntegrityError("Lead link failed")
        return identity


def _save_fields(path: Path, original: Lead, changes: Lead) -> bool:
    key = int(original["Job Scout ID"])
    with (
        closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=3)) as db,
        db,
    ):
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            "SELECT fields,application_ref FROM leads WHERE job_id=?", (key,)
        ).fetchone()
        if not row or row[1] or lead_group(original) not in ("Priority", "Review"):
            raise ValueError("This lead is no longer available for editing.")
        stored = json.loads(row[0])
        if _values(stored) != {
            k: v for k, v in original.items() if k != "_display_sources"
        }:
            raise ValueError("This lead has changed. Reopen it before saving.")
        updates = {k: v for k, v in changes.items() if v != original.get(k, "")}
        if not updates:
            return False
        stored.update(updates)
        db.execute(
            "UPDATE leads SET fields=? WHERE job_id=?",
            (json.dumps(stored, sort_keys=True), key),
        )
        return True


def _values(data: dict[str, object]) -> Lead:
    return {k: "" if v is None else str(v) for k, v in data.items()}


def ranking_key(lead: Lead) -> str:
    """Invalidate stale scores after identity edits, independently of queue and feedback."""
    fields = [
        lead.get(k, "")
        for k in (
            "Job Scout ID",
            "Employer",
            "Job title",
            "Application URL",
            "Technical fit",
            "Description SHA-256",
        )
    ]
    return hashlib.sha256(json.dumps(fields).encode()).hexdigest()


def hybrid_order(rows: list[Lead], scores: dict[str, float]) -> None:
    """Only move comparable leads among their own slots. Ties retain prior order."""
    positions = [i for i, row in enumerate(rows) if ranking_key(row) in scores]
    ordered = sorted(
        (rows[i] for i in positions), key=lambda r: -scores[ranking_key(r)]
    )
    for i, row in zip(positions, ordered, strict=True):
        rows[i] = row


def queues(
    path: Path = LEADS, applications: Path | None = None
) -> dict[str, list[Lead]]:
    """Use the ranked application queue; never fall back to an older score bucket."""
    groups: dict[str, list[Lead]] = {"Priority": [], "Review": [], "Unclassified": []}
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        scores: dict[str, float] = {}
        if db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='web_order'"
        ).fetchone():
            scores = dict(db.execute("SELECT identity,hybrid FROM web_order"))
        for group, lead in selection(db, _history(path, applications)):
            if group in groups:
                groups[group].append(lead)
    for rows in groups.values():
        rows.sort(
            key=lambda row: (
                int(row["Daily rank"]) if row["Daily rank"].isdigit() else 9999
            )
        )
        # Historical rolling ranks break ties. Never overwrite the saved ranks.
        limited = [r for r in rows if r.get("Evaluation") == "preliminary"]
        full = [r for r in rows if r.get("Evaluation") != "preliminary"]
        if full and all(
            r.get("Application priority") and r.get("Technical fit") for r in full
        ):
            try:
                full.sort(
                    key=lambda r: (
                        -float(r["Application priority"]),
                        -float(r["Technical fit"]),
                    )
                )
            except ValueError:
                pass  # Unscored snapshots retain their original ordering.
        rows[:] = full + limited
        if scores and rows is not groups["Unclassified"]:
            hybrid_order(rows, scores)
    return groups


def search_leads(groups: dict[str, list[Lead]], query: str) -> dict[str, list[Lead]]:
    """Filter only the already selected queues without modifying card data or order."""
    terms = query.casefold().split()
    if not terms:
        return groups
    active = ("Priority", "Review")

    def matches(row: Lead) -> bool:
        fields = (row.get("Job title"), row.get("Employer"), row.get("Location"))
        text = " ".join(value for value in fields if value).casefold()
        return all(term in text for term in terms)

    return {group: [row for row in groups[group] if matches(row)] for group in active}


def lead_entry(lead: Lead, group: str) -> tuple[str, str]:
    """Use the application card's escaping, link rendering and location labels."""
    cv = suggested_cv(lead)
    fields = display(
        (
            lead["Employer"],
            lead["Job title"],
            lead["Location"],
            lead["Application URL"],
            "",
            cv,
            "",
        )
    )
    position = fields["Position"] or "—"
    company = fields["Company"] or "—"
    badge = (
        ":green-badge[★ Priority]" if group == "Priority" else ":blue-badge[◇ Review]"
    )
    for source in ("Website", "Email"):
        if (
            source
            in lead.get("_display_sources", lead.get("Discovery sources", "")).split()
        ):
            badge += f" :gray-badge[{source}]"
    if (
        lead.get("Evaluation") == "preliminary"
        or lead.get("Enrichment confidence") == "high"
    ):
        badge += " :orange-badge[Limited Information]"
    details = {
        "Position": position,
        "Company": company,
        "Location": fields["Location"],
        "Job URL": fields["Job URL"],
        "Suggested CV": fields["CV Used"],
        "Status": group,
        "Notes": plain(lead.get("Notes", "")),
        "Qualification Concerns": plain(lead["Qualification check"]),
    }
    return f"**{position}**\n*{company}* {badge}", "  \n".join(
        f"**{label}:** {value or '—'}" for label, value in details.items()
    )


def run_discovery() -> str:
    """Use the existing Legacy environment, without importing it into Streamlit."""
    root = Path(__file__).resolve().parent
    try:
        process = subprocess.run(
            [str(root / ".venv/bin/python"), "-B", "web_discovery.py"],
            cwd=root,
            capture_output=True,
            text=True,
            check=True,
            timeout=180,
        )
        result = json.loads(process.stdout)
    except (OSError, subprocess.SubprocessError, ValueError) as error:
        raise RuntimeError(
            "Discovery did not complete. Check the Legacy .venv, private configuration and databases."
        ) from error
    if result.get("busy"):
        return "Discovery is already running."
    priority, review = result["priority"], result["review"]
    message = (
        f"Examined {result['examined']} jobs · Added {priority + review} "
        f"({priority} Priority, {review} Review) · Already known: {result['known']}"
    )
    if "gmail_examined" in result:
        message = message.replace(" jobs ·", " employer-feed postings ·", 1)
        message += (
            f" · Gmail: {result['gmail_examined']} checked, {result['gmail_extracted']} extracted, "
            f"{result['gmail_duplicates']} duplicates, {result['gmail_enriched']} enriched, "
            f"{result['gmail_preliminary']} preliminary, added {result['gmail_priority']} Priority / "
            f"{result['gmail_review']} Review, {result['gmail_unusable']} unusable, "
            f"{result.get('gmail_conflicts', 0)} conflicts, {result['gmail_errors']} errors"
        )
    if "neural" in result:
        message += f" · New leads scored: {result['neural']} · Neural fallbacks: {result['fallbacks']}"
        message += f" · Existing leads scored: {result['existing_scored']} · Existing fallbacks: {result['existing_fallbacks']}"
    if "reconsidered" in result:
        message += (
            f" · Archives reconsidered: {result['reconsidered']} ({result['reopened']} reopened)"
            f" · Existing enriched: {result['enriched']} · Reassessed: {result['reassessed']}"
            f" · Updated leads scored: {result['updated_scored']} · Updated fallbacks: {result['updated_fallbacks']}"
            f" · Preliminary skipped: {result['preliminary_skipped']} · Inputs unavailable: {result['inputs_unavailable']}"
            f" · Inference failures: {result['inference_failures']}"
        )
    if result["errors"]:
        message += " · Errors: " + "; ".join(result["errors"])
    return message


def model_action(action: str, ref: str = "") -> dict[str, Any]:
    """Only explicit button handlers may invoke this isolated worker."""
    import os

    root = Path(__file__).resolve().parent
    try:
        process = subprocess.run(
            [str(web_shadow.PYTHON), "-B", "web_retrain.py", action, ref],
            env={**os.environ, "PYTHONPATH": str(root / "src")},
            cwd=root,
            capture_output=True,
            text=True,
            check=True,
            timeout=180,
        )
        response: dict[str, Any] = json.loads(process.stdout)
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        raise RuntimeError(
            "Model operation failed. Check the local ML environment, private snapshots and available labels. Refresh to verify the active version."
        ) from exc
    if "error" in response:
        raise RuntimeError(response["error"])
    return response
