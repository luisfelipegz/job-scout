"""Bounded optional Gmail input for the existing discovery worker."""

import json
import sqlite3
import subprocess
import sys
import time
from collections import Counter
from contextlib import closing
from dataclasses import asdict, dataclass, field
from pathlib import Path

import gmail_auth
from gmail_alerts import PARSER, Alert, combine, scan, valid_title
from job_scout import daily, storage
from job_scout.config import Company
from job_scout.expansion.intake import resolve
from job_scout.models import JobPosting
from job_scout.posting_identity import canonical
from job_scout.retrieval import retrieve


def reference(url: str) -> str:
    pair = resolve(url)
    if pair and pair[0] in {"greenhouse", "lever", "ashby", "smartrecruiters"}:
        provider, board = pair
        path = canonical(url).split("?")[0].removesuffix("/apply")
        identifier = path.split("/")[-1]
        if provider == "smartrecruiters" and identifier.partition("-")[0].isdigit():
            identifier = identifier.partition("-")[0]
        return json.dumps([provider, board, identifier])
    return canonical(url)


@dataclass
class Batch:
    messages: dict[str, list[Alert]] = field(default_factory=dict)
    examined: int = 0
    errors: int = 0
    extra: list[JobPosting] = field(default_factory=list)
    issue: str = ""
    recovered: list[Alert] = field(default_factory=list)
    enriched: set[str] = field(default_factory=set)
    preliminary: int = 0
    priority: int = 0
    review: int = 0
    unusable: int = 0
    overlaps: set[str] = field(default_factory=set)
    outcomes: dict[str, str] = field(default_factory=dict)
    links: dict[str, list[Alert]] = field(default_factory=dict)
    conflicts: set[str] = field(default_factory=set)

    complete_boards: set[tuple[str, str]] = field(default_factory=set)

    def __post_init__(self) -> None:
        for cards in self.messages.values():
            for card in cards:
                self.links.setdefault(reference(card.url), []).append(card)

        for card in self.recovered:
            self.links.setdefault(reference(card.url), []).append(card)

        for k, cards in self.links.items():
            if k in self.conflicts or combine(cards).conflict:
                self.conflicts.add(k)
                self.outcomes[k] = "Conflicting extraction evidence"

    def mark_known(self, known: set[str]) -> None:
        for k, cards in self.links.items():
            if k in self.conflicts:
                continue
            if k in known or any(canonical(c.url) in known for c in cards):
                self.outcomes[k] = "known"

    def match(self, job: JobPosting) -> str:
        for k in (
            json.dumps([job.source, job.board_id, job.job_id]),
            reference(job.url),
        ):
            if k in self.links and k not in self.conflicts:
                return k
        return ""

    def store(self, db: sqlite3.Connection) -> None:
        if not self.messages and not self.recovered:
            return
        db.execute(
            "CREATE TABLE IF NOT EXISTS gmail_messages(message_id TEXT PRIMARY KEY)"
        )
        db.execute("""CREATE TABLE IF NOT EXISTS gmail_postings(
            posting_key TEXT PRIMARY KEY, evidence TEXT NOT NULL, outcome TEXT NOT NULL)""")
        if not any(
            r[1] == "parser" for r in db.execute("PRAGMA table_info(gmail_messages)")
        ):
            db.execute(
                "ALTER TABLE gmail_messages ADD COLUMN parser INTEGER NOT NULL DEFAULT 1"
            )
        for k, cards in self.links.items():
            existing = db.execute(
                "SELECT evidence,outcome FROM gmail_postings WHERE posting_key=?", (k,)
            ).fetchone()
            evidence = json.loads(existing[0]) if existing else {}
            for c in cards:
                # Never fill absent fields from a superseded, shifted extraction.
                if c.message in self.messages:
                    old = evidence.get(c.message, {})
                    record = asdict(c) | {"parser": PARSER}
                    previous = old.get("history", [])
                    if old and old.get("parser", 0) < PARSER:
                        previous = [
                            *previous,
                            {
                                key: value
                                for key, value in old.items()
                                if key != "history"
                            },
                        ]
                    if previous:
                        record["history"] = previous
                    evidence[c.message] = record
            outcome = self.outcomes.get(k, "Incomplete: missing or invalid title")
            if (
                existing
                and outcome == "known"
                and existing[1].startswith(("preliminary ", "lead "))
            ):
                outcome = existing[1]
            if (
                existing
                and existing[1] == outcome
                and json.loads(existing[0]) == evidence
            ):
                continue
            db.execute(
                """INSERT INTO gmail_postings VALUES (?,?,?)
                ON CONFLICT(posting_key) DO UPDATE SET evidence=excluded.evidence,outcome=excluded.outcome""",
                (k, json.dumps(evidence), outcome),
            )
        db.executemany(
            "INSERT INTO gmail_messages(message_id,parser) VALUES (?,?) ON CONFLICT(message_id) DO UPDATE SET parser=excluded.parser WHERE parser<excluded.parser",
            [(m, PARSER) for m in self.messages],
        )

    def summary(self) -> dict[str, int | list[str]]:
        count = sum(map(len, self.messages.values()))
        fresh = {reference(c.url) for cards in self.messages.values() for c in cards}
        duplicates = self.overlaps | {
            k
            for k, v in self.outcomes.items()
            if v in {"known", "application duplicate"}
        }
        return {
            "gmail_examined": self.examined,
            "gmail_extracted": count,
            "gmail_incomplete": len(self.links.keys() - self.outcomes.keys()),
            "gmail_enriched": len(self.enriched),
            "gmail_preliminary": self.preliminary,
            "gmail_priority": self.priority,
            "gmail_review": self.review,
            "gmail_unusable": self.unusable,
            "gmail_conflicts": len(self.conflicts),
            "gmail_duplicates": count - len(fresh) + len(fresh & duplicates),
            "gmail_errors": self.errors,
        }


def collect(home: Path, leads: Path, extra: list[Company]) -> Batch:
    with closing(sqlite3.connect(leads.as_uri() + "?mode=ro", uri=True)) as db:
        seen = (
            {r[0] for r in db.execute("SELECT message_id FROM gmail_messages")}
            if db.execute(
                "SELECT 1 FROM sqlite_master WHERE name='gmail_messages'"
            ).fetchone()
            else set()
        )
        parsed = (
            {
                r[0]
                for r in db.execute(
                    "SELECT message_id FROM gmail_messages WHERE parser>=?", (PARSER,)
                )
            }
            if any(
                r[1] == "parser"
                for r in db.execute("PRAGMA table_info(gmail_messages)")
            )
            else set()
        )
        saved: list[Alert] = []
        prior: dict[str, list[Alert]] = {}
        disputed: dict[str, set[str]] = {}
        retry: set[str] = set()
        if db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='gmail_postings'"
        ).fetchone():
            for k, raw, outcome in db.execute(
                "SELECT posting_key,evidence,outcome FROM gmail_postings"
            ):
                cards = [
                    Alert(
                        **{key: value for key, value in v.items() if key != "history"}
                    )
                    for v in json.loads(raw).values()
                ]
                if outcome.startswith("Conflicting") or (
                    cards and combine(cards).conflict
                ):
                    disputed[k] = {c.message for c in cards if c.parser < PARSER}
                if (
                    outcome.startswith(
                        ("Incomplete", "Conflicting", "excluded by preliminary", "Held")
                    )
                    or any(
                        not valid_title(c.title) or not c.employer or not c.location
                        for c in cards
                    )
                    or (cards and combine(cards).conflict)
                ):
                    retry.update(
                        c.message
                        for c in cards
                        if c.message in seen and c.message not in parsed
                    )
                for card in cards:
                    if card.parser >= PARSER:
                        prior.setdefault(k, []).append(card)
                    if (
                        card.parser >= PARSER
                        and outcome.startswith(("Incomplete", "preliminary"))
                        and resolve(card.url)
                    ):
                        saved.append(card)
    messages, examined, errors = (
        scan(home, seen - retry, retry=tuple(sorted(retry)))
        if retry
        else scan(home, seen)
    )
    # Check earlier clean observations too, including across bounded retry runs.
    fresh = {reference(card.url) for group in messages.values() for card in group}
    saved = [
        c for c in saved if c.message not in retry and reference(c.url) not in fresh
    ]
    for k in sorted(fresh):
        saved.extend(prior.get(k, []))
    batch = Batch(
        messages,
        examined,
        errors,
        recovered=[c for c in saved if c.message not in messages],
    )
    for k in fresh & disputed.keys():
        observed = combine(batch.links[k])
        if (
            not observed.title
            or not observed.employer
            or (disputed[k] & retry) - messages.keys()
        ):
            batch.conflicts.add(k)
            batch.outcomes[k] = "Conflicting extraction evidence"
    # Only registered, public companies passed by the parent. No URL from mail
    # becomes a request destination. Only explicitly linked postings can enter.
    targets = {resolve(c.url) for cards in batch.links.values() for c in cards}
    boards = [c for c in extra if (c.provider, c.board_id) in targets][:2]
    for company, feed in retrieve(boards):
        jobs, warning, _ = daily.scan(company, feed, Counter())
        if not warning:
            batch.complete_boards.add((company.provider, company.board_id))
        batch.errors += int(bool(warning))
        batch.extra.extend(
            job
            for job in jobs
            if batch.match(job) and job.description and job.description.strip()
        )
    return batch


def optional(
    legacy: Path, leads: Path, extra: list[Company], start: float
) -> Batch | None:
    home = legacy.parent / "gmail"
    if not gmail_auth.connected(home):
        return None
    try:
        if extra:
            with closing(
                sqlite3.connect(legacy.resolve().as_uri() + "?mode=ro", uri=True)
            ) as db:
                verified = set(
                    db.execute(
                        "SELECT source,board FROM sources WHERE verified_at IS NOT NULL AND careers_url IS NOT NULL AND status='active' AND access='public' AND restrictions='' AND mechanism='public_board'"
                    )
                )
            extra = [c for c in extra if (c.provider, c.board_id) in verified]
        budget = min(30.0, 125 - (time.monotonic() - start))
        if budget < 2:
            raise TimeoutError
        response = subprocess.run(
            [sys.executable, "-B", str(Path(__file__).resolve())],
            input=json.dumps(
                [
                    str(home),
                    str(leads),
                    [[c.name, c.board_id, c.provider] for c in extra],
                ]
            ),
            capture_output=True,
            text=True,
            check=True,
            timeout=budget,
        )
        data = json.loads(response.stdout)
        if data.get("issue"):
            return Batch(
                issue=gmail_auth.RECONNECT
                if data["issue"] == "revoked"
                else "Gmail unavailable. Check connection.",
                errors=1,
            )
        return Batch(
            {k: [Alert(**v) for v in cards] for k, cards in data["messages"].items()},
            data["examined"],
            data["errors"],
            [storage.restore(json.dumps(j)) for j in data["extra"]],
            recovered=[Alert(**r) for r in data.get("recovered", [])],
            conflicts=set(data.get("conflicts", [])),
            complete_boards={(s, b) for s, b in data.get("complete_boards", [])},
        )
    except Exception:  # noqa: BLE001 - optional source must fail closed without logging content
        return Batch(issue="Gmail unavailable or timed out.", errors=1)


if __name__ == "__main__":
    try:
        folder, path, rows = json.load(sys.stdin)
        result = collect(Path(folder), Path(path), [Company(*r) for r in rows])
        print(
            json.dumps(
                {
                    "messages": {
                        m: [asdict(c) for c in cards]
                        for m, cards in result.messages.items()
                    },
                    "recovered": [asdict(c) for c in result.recovered],
                    "conflicts": sorted(result.conflicts),
                    "examined": result.examined,
                    "errors": result.errors,
                    "extra": [asdict(j) for j in result.extra],
                    "complete_boards": sorted(result.complete_boards),
                },
                default=lambda dt: dt.isoformat(),
            )
        )
    except gmail_auth.AuthorizationError as exc:
        print(
            json.dumps(
                {"issue": "revoked" if str(exc) == gmail_auth.RECONNECT else "error"}
            )
        )
    except Exception:  # noqa: BLE001 - optional source must fail closed without logging content
        print('{"issue":"error"}')
