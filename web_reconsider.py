"""Recheck prior machine decisions with the current run's employer evidence."""

import hashlib
import json
import sqlite3
from pathlib import Path

import lead_recovery as recovery
import skill_bank
import web_shadow
from evidence_decision import Route, decide
from gmail_alerts import Alert, combine
from gmail_discovery import Batch
from job_scout.daily import Settings
from job_scout.posting_identity import role, urls
from lead_bank import Lead, Submissions, _current_cards, is_archived

# Bump for assessment rule changes not already covered by Settings.signature.
RULES = "reconsider-1"
EXCLUDED = "excluded by preliminary screening"


def digest(*parts: object) -> str:
    return hashlib.sha256(repr(parts).encode()).hexdigest()


def context(legacy: Path, db: sqlite3.Connection, settings: Settings) -> str:
    skills = []
    if db.execute("PRAGMA table_info(skill_inventory)").fetchone():
        skills = [
            (
                s.identity,
                s.name,
                s.practical_value,
                s.theoretical_value,
                s.confirmed,
                s.theory_confirmed,
            )
            for s in skill_bank.load_skills(legacy.resolve())
        ]
    try:
        model = web_shadow.state(legacy)["active"]
    except (ValueError, KeyError, TypeError, OSError):
        model = "unavailable"
    return digest(RULES, settings.signature, model, skills)


def hidden(row: Lead) -> bool:
    return bool(
        row.get("Enrichment excluded")
        and row.get("Enrichment confidence")
        and row.get("Lead status") in {"New", "Interested", "Revisit"}
        and not is_archived(row)
        and not row.get("Duplicate of")
        and not row.get("Alert hold")
    )


def retryable(db: sqlite3.Connection) -> dict[str, bool]:
    """Only previously seen, untouched employer identities. Never replay a stale body."""
    columns = {r[1] for r in db.execute("PRAGMA table_info(jobs)")}
    if not {"feedback", "application", "queue"} <= columns:
        return {}
    return {
        json.dumps([s, b, i]): q == "audit"
        for s, b, i, q in db.execute(
            "SELECT source,board,external_id,queue FROM jobs WHERE feedback='unseen' AND application='none'"
        )
    }


def existing_roles(db: sqlite3.Connection) -> set[tuple[str, str] | None]:
    return {
        role(company, title)
        for company, title in db.execute(
            """SELECT json_extract(fields,'$.Employer'),json_extract(fields,'$."Job title"') FROM leads"""
        )
        if company and title
    }


class Replay:
    """One digest per decision. Original observations stay in gmail_postings."""

    def __init__(self, db: sqlite3.Connection) -> None:
        self.cache: dict[str, tuple[str, str]] = {}
        if db.execute("PRAGMA table_info(reconsider_cache)").fetchone():
            self.cache = {
                k: (h, v) for k, h, v in db.execute("SELECT * FROM reconsider_cache")
            }
        self.pending: dict[str, tuple[str, str]] = {}

    def save(self, db: sqlite3.Connection) -> None:
        if self.pending:
            db.execute(
                "CREATE TABLE IF NOT EXISTS reconsider_cache (identity TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, outcome TEXT NOT NULL)"
            )
            db.executemany(
                "INSERT OR REPLACE INTO reconsider_cache VALUES(?,?,?)",
                [(key, *v) for key, v in self.pending.items()],
            )

    def waiting(
        self,
        db: sqlite3.Connection,
        batch: Batch | None,
        history: Submissions,
        settings: Settings,
        reserved: set[tuple[str, str] | None],
    ) -> list[Lead]:
        cards: dict[str, list[Alert]] = {}
        if db.execute("PRAGMA table_info(gmail_postings)").fetchone():
            for key, raw in db.execute(
                "SELECT posting_key,evidence FROM gmail_postings WHERE outcome=? ORDER BY posting_key",
                (EXCLUDED,),
            ):
                items = []
                for record in _current_cards(raw):
                    record.pop("history", None)
                    if record.get("invalid_reason") != "section heading":
                        items.append(Alert(**record))
                if items:
                    cards[key] = items
        if batch:
            for key, items in batch.links.items():
                if key in batch.conflicts or key in batch.outcomes:
                    cards.pop(key, None)
                elif items:
                    merged = {c.message: c for c in cards.get(key, [])}
                    merged.update({c.message: c for c in items})
                    cards[key] = list(merged.values())
        linked = set()
        for (raw,) in db.execute("SELECT fields FROM leads"):
            row = json.loads(raw)
            linked.update(recovery.identities(row))
        waiting = []
        for key, items in cards.items():
            card = combine(items)
            pair = role(card.employer, card.title)
            keys = {key} | urls(card.url)
            if (
                not pair
                or pair in reserved
                or keys & linked
                or history.matches(card.employer, card.title, keys)
            ):
                continue
            stamp = digest(
                RULES,
                settings.signature,
                card.title,
                card.employer,
                card.location,
                card.snippet,
                card.seniority,
                card.conflict,
                card.invalid_reason,
                card.employment_type,
            )
            prior = self.cache.get(key)
            if prior and prior[0] == stamp:
                route = prior[1]
            else:
                route = decide(card, settings).route.value
                if route != Route.CONTINUE:
                    self.pending[key] = (stamp, route)
            if route == Route.EXCLUDE:
                continue
            if route == Route.CONTINUE and batch and key in batch.links:
                continue
            reserved.add(pair)
            candidate: Lead = {
                "Employer": card.employer,
                "Job title": card.title,
                "Location": card.location,
                "Application URL": card.url,
                "Employment type": card.employment_type,
                "Evaluation": "preliminary",
                "Posting key": key,
            }
            recovery.sources(candidate, cards=items)
            waiting.append(candidate)
        return waiting
