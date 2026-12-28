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
import gmail_efinancial as ef
import gmail_glassdoor as gd
import gmail_handshake as hs
import gmail_indeed as indeed
import gmail_linkedin as li
from gmail_alerts import PARSER, Alert, combine, scan, valid_title
from gmail_coverage import Coverage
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

    coverage: Coverage = field(default_factory=Coverage)
    screened: set[str] = field(default_factory=set)
    added: dict[str, str] = field(default_factory=dict)
    full_recommendations: set[str] = field(default_factory=set)

    ef_keys: dict[str, str] = field(default_factory=dict)
    glassdoor_attempts: set[str] = field(default_factory=set)
    indeed_attempts: set[str] = field(default_factory=set)
    ef_attempts: set[str] = field(default_factory=set)
    ef_incomplete: set[str] = field(default_factory=set)
    linkedin_incomplete: set[str] = field(default_factory=set)

    def card_key(self, card: Alert) -> str:
        key = reference(card.url)
        if card.platform == ef.PROVIDER and (number := ef.identifier(card.url)):
            return self.ef_keys.setdefault(number, key)
        return key

    def _fresh(self, card: Alert) -> bool:
        # A targeted eFinancialCareers retry can retain an old observation
        # from the same digest as complementary evidence for another message.
        if card.platform == ef.PROVIDER:
            return card in self.messages.get(card.message, [])
        return card.message in self.messages

    def record_coverage(self, db: sqlite3.Connection) -> None:
        stats = self.coverage
        attributed_errors = sum(c.get("errors", 0) for c in stats.counts.values())
        stats.add("unknown", "errors", max(0, self.errors - attributed_errors))
        for key, cards in self.links.items():
            fresh = [c for c in cards if self._fresh(c)]
            provider = (fresh or cards)[0].platform
            if provider == gd.PROVIDER:
                stats.add(
                    provider,
                    "recovered_refs",
                    sum(c.glassdoor_recovered for c in fresh),
                )
            # Count one outcome per shared reference; repeated occurrences
            # are attributed to the actual originating email.
            for c in fresh[1:]:
                stats.add(c.platform, "duplicates")
            outcome = self.outcomes.get(key, "")
            if not fresh:
                stats.add(provider, "recovered_refs")
            elif key in self.overlaps or outcome in {"known", "application duplicate"}:
                stats.add(provider, "duplicates")
            for metric, flag in (
                ("conflicts", key in self.conflicts),
                ("application_duplicates", outcome == "application duplicate"),
                ("preliminary_evaluations", key in self.screened),
                ("full_evaluations", key in self.enriched),
                (
                    "preliminary",
                    outcome.startswith("preliminary ") and key in self.screened,
                ),
                ("full", key in self.full_recommendations),
            ):
                if flag:
                    stats.add(provider, metric)
            if key in self.added:
                stats.add(provider, self.added[key])
        stats.save(db, PARSER)

    def __post_init__(self) -> None:
        for cards in self.messages.values():
            for card in cards:
                self.links.setdefault(self.card_key(card), []).append(card)

        for card in self.recovered:
            self.links.setdefault(self.card_key(card), []).append(card)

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
        if not self.messages and not self.recovered and not self.linkedin_incomplete:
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
                if self._fresh(c):
                    old = evidence.get(c.message, {})
                    record = asdict(c) | {"parser": PARSER}
                    if not c.handshake_version:
                        record.pop("handshake_version")
                    if not c.linkedin_version:
                        record.pop("linkedin_version")
                    previous = old.get("history", [])
                    if old and (
                        old.get("parser", 0) < PARSER
                        or old.get("linkedin_version", 0) < c.linkedin_version
                        or old.get("ef_version", 0) < c.ef_version
                        or old.get("indeed_version", 0) < c.indeed_version
                        or old.get("glassdoor_version", 0) < c.glassdoor_version
                    ):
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

        if self.linkedin_incomplete:
            if not any(
                r[1] == "linkedin_v1_failures"
                for r in db.execute("PRAGMA table_info(gmail_messages)")
            ):
                db.execute(
                    "ALTER TABLE gmail_messages ADD COLUMN linkedin_v1_failures INTEGER NOT NULL DEFAULT 0"
                )
            db.executemany(
                "UPDATE gmail_messages SET linkedin_v1_failures=linkedin_v1_failures+1 WHERE message_id=? AND linkedin_v1_failures<2",
                [(m,) for m in self.linkedin_incomplete],
            )

        if self.ef_incomplete:
            if not any(
                r[1] == "ef_v2_failures"
                for r in db.execute("PRAGMA table_info(gmail_messages)")
            ):
                db.execute(
                    "ALTER TABLE gmail_messages ADD COLUMN ef_v2_failures INTEGER NOT NULL DEFAULT 0"
                )
            db.executemany(
                "UPDATE gmail_messages SET ef_v2_failures=ef_v2_failures+1 WHERE message_id=? AND ef_v2_failures<2",
                [(m,) for m in self.ef_incomplete],
            )

        if self.ef_attempts:
            if not any(
                r[1] == "ef_version"
                for r in db.execute("PRAGMA table_info(gmail_messages)")
            ):
                db.execute(
                    "ALTER TABLE gmail_messages ADD COLUMN ef_version INTEGER NOT NULL DEFAULT 0"
                )
            db.executemany(
                "UPDATE gmail_messages SET ef_version=? WHERE message_id=? AND ef_version<?",
                [(ef.VERSION, m, ef.VERSION) for m in self.ef_attempts],
            )

        if self.indeed_attempts:
            if not any(
                r[1] == "indeed_version"
                for r in db.execute("PRAGMA table_info(gmail_messages)")
            ):
                db.execute(
                    "ALTER TABLE gmail_messages ADD COLUMN indeed_version INTEGER NOT NULL DEFAULT 0"
                )
            db.executemany(
                "UPDATE gmail_messages SET indeed_version=? WHERE message_id=? AND indeed_version<?",
                [(indeed.VERSION, m, indeed.VERSION) for m in self.indeed_attempts],
            )

        if self.glassdoor_attempts:
            if not any(
                r[1] == "glassdoor_version"
                for r in db.execute("PRAGMA table_info(gmail_messages)")
            ):
                db.execute(
                    "ALTER TABLE gmail_messages ADD COLUMN glassdoor_version INTEGER NOT NULL DEFAULT 0"
                )
            db.executemany(
                "UPDATE gmail_messages SET glassdoor_version=? WHERE message_id=? AND glassdoor_version<?",
                [(gd.VERSION, m, gd.VERSION) for m in self.glassdoor_attempts],
            )

    def summary(self) -> dict[str, int | list[str]]:
        count = sum(map(len, self.messages.values()))
        fresh = {self.card_key(c) for cards in self.messages.values() for c in cards}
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


def handshake_recovery(
    db: sqlite3.Connection,
    replay: dict[str, list[Alert]],
    approved: dict[str, set[str]],
) -> Batch:
    """Prepare one explicit, authenticated replay of at most two rejected digests.

    The caller supplies independently verified canonical URLs per message.
    Fail closed before screening. No mailbox access, automatic retry or
    replacement of coverage evidence. Store only after normal queue checks.
    """
    if not 1 <= len(approved) <= 2 or not replay.keys() <= approved.keys():
        raise ValueError("Unexpected Handshake replay scope")
    coverage, seen = Coverage.load(db)
    messages: dict[str, list[Alert]] = {}
    for key, cards in replay.items():
        if db.execute(
            "SELECT 1 FROM gmail_messages WHERE message_id=?", (key,)
        ).fetchone():
            continue
        prior = seen.get(coverage.fingerprint(key))
        if prior not in (["handshake", "authentication"], ["handshake", "subject"]):
            raise ValueError("Unrecognized Handshake rejection")
        if (
            not 1 <= len(cards) <= 40
            or len(cards) != len(approved[key])
            or {c.url for c in cards} != approved[key]
            or any(
                c.message != key
                or c.platform != hs.PROVIDER
                or c.handshake_version != hs.VERSION
                or c.parser != PARSER
                or not c.url
                or hs.destination(c.url) != c.url
                or c.conflict
                or not valid_title(c.title)
                or not c.employer
                or not c.location
                for c in cards
            )
        ):
            raise ValueError("Incomplete or disputed Handshake replay")
        messages[key] = cards
    batch = Batch(messages)
    if batch.conflicts:
        raise ValueError("Conflicting Handshake digests")
    return batch


def linkedin_targets(db: sqlite3.Connection) -> dict[str, set[str]]:
    """Select only known LinkedIn observations. Shared v4 is not a recovery marker."""
    columns = {r[1] for r in db.execute("PRAGMA table_info(gmail_messages)")}
    if not columns or not db.execute("PRAGMA table_info(gmail_postings)").fetchone():
        return {}
    eligible = {r[0] for r in db.execute("SELECT message_id FROM gmail_messages")}
    if li.VERSION == 1 and "linkedin_v1_failures" in columns:
        eligible.difference_update(
            r[0]
            for r in db.execute(
                "SELECT message_id FROM gmail_messages WHERE linkedin_v1_failures>=2"
            )
        )
    targets: dict[str, set[str]] = {}
    for key, raw in db.execute("SELECT posting_key,evidence FROM gmail_postings"):
        for message, record in json.loads(raw).items():
            url = record["url"]
            if (
                message in eligible
                and record["platform"] == li.PROVIDER
                and record.get("linkedin_version", 0) < li.VERSION
                and url.startswith(li.PREFIX)
                and url.removeprefix(li.PREFIX).isdigit()
                and reference(url) == key
            ):
                targets.setdefault(message, set()).add(url)
    return targets


def linkedin_recovery(db: sqlite3.Connection, replay: dict[str, list[Alert]]) -> Batch:
    """Prepare a bounded batch from explicitly supplied authenticated replay results.

    No mailbox calls or automatic lookback exceptions. A missing message has
    not been attempted. An empty parsed message is an unsuccessful attempt.
    Store with Batch.store inside the caller's transaction after validation.
    """
    targets = linkedin_targets(db)
    messages: dict[str, list[Alert]] = {}
    incomplete = set()
    for message, urls in targets.items():
        if message not in replay:
            continue
        cards = replay[message]
        # Fail closed for the whole message on missing, duplicate or shifted IDs.
        if (
            len(cards) != len(urls)
            or {c.url for c in cards} != urls
            or any(
                c.message != message
                or c.platform != li.PROVIDER
                or c.linkedin_version != li.VERSION
                or c.parser != PARSER
                or c.conflict
                or not li.complete(c)
                for c in cards
            )
        ):
            incomplete.add(message)
            continue
        messages[message] = cards
    prior = []
    outcomes = {}
    for key in {reference(c.url) for group in messages.values() for c in group}:
        raw, outcome = db.execute(
            "SELECT evidence,outcome FROM gmail_postings WHERE posting_key=?", (key,)
        ).fetchone()
        outcomes[key] = outcome
        for m, record in json.loads(raw).items():
            if m not in messages:
                prior.append(
                    Alert(**{k: v for k, v in record.items() if k != "history"})
                )
    # A message is replaced as a unit. Propagate failures only through
    # shared posting IDs, including transitive links between digests.
    conflicts = Batch(messages, recovered=prior).conflicts
    blocked = set(conflicts)
    for m in incomplete:
        blocked.update(reference(url) for url in targets[m])
    while blocked:
        related = {
            m
            for m, cards in messages.items()
            if any(reference(c.url) in blocked for c in cards)
        }
        if not related:
            break
        for m in related:
            blocked.update(reference(c.url) for c in messages.pop(m))
        incomplete.update(related)
    batch = Batch(
        messages,
        recovered=[c for c in prior if reference(c.url) not in blocked],
        linkedin_incomplete=incomplete,
        conflicts=conflicts,
    )
    for key in batch.links:
        previous = outcomes[key]
        card = combine(batch.links[key])
        if not card.title:
            batch.outcomes[key] = "Held: contextual heading"
        elif previous.startswith(
            ("Conflicting", "Incomplete", "Held: contextual heading")
        ):
            batch.outcomes[key] = "Held: pending screening"
        else:
            batch.outcomes[key] = previous
    return batch


def collect(home: Path, leads: Path, extra: list[Company]) -> Batch:
    with closing(sqlite3.connect(leads.as_uri() + "?mode=ro", uri=True)) as db:
        coverage, observations = Coverage.load(db)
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
        ef_keys: dict[str, str] = {}
        ef_targets: dict[str, set[str]] = {}
        ef_done = (
            {
                r[0]
                for r in db.execute(
                    "SELECT message_id FROM gmail_messages WHERE ef_version>=?",
                    (ef.VERSION,),
                )
            }
            if any(
                r[1] == "ef_version"
                for r in db.execute("PRAGMA table_info(gmail_messages)")
            )
            else set()
        )
        # Pause after one retry. Keep the prior version and original evidence
        # available for a future parser revision or explicit diagnostic review.
        if ef.VERSION == 2 and any(
            r[1] == "ef_v2_failures"
            for r in db.execute("PRAGMA table_info(gmail_messages)")
        ):
            ef_done.update(
                r[0]
                for r in db.execute(
                    "SELECT message_id FROM gmail_messages WHERE ef_v2_failures>=2"
                )
            )
        indeed_retry: set[str] = set()
        indeed_done = (
            {
                r[0]
                for r in db.execute(
                    "SELECT message_id FROM gmail_messages WHERE indeed_version>=?",
                    (indeed.VERSION,),
                )
            }
            if any(
                r[1] == "indeed_version"
                for r in db.execute("PRAGMA table_info(gmail_messages)")
            )
            else set()
        )
        glassdoor_done = (
            {
                r[0]
                for r in db.execute(
                    "SELECT message_id FROM gmail_messages WHERE glassdoor_version>=?",
                    (gd.VERSION,),
                )
            }
            if any(
                r[1] == "glassdoor_version"
                for r in db.execute("PRAGMA table_info(gmail_messages)")
            )
            else set()
        )
        # No posting row exists for the old parser's zero-link messages.
        glassdoor_retry = {
            m
            for m in seen - glassdoor_done
            if observations.get(coverage.fingerprint(m)) == [gd.PROVIDER, "no_urls"]
        }
        saved: list[Alert] = []
        prior: dict[str, list[Alert]] = {}
        disputed: dict[str, set[str]] = {}
        retry: set[str] = set()
        extracted: set[str] = set()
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
                    extracted.add(card.message)
                    if card.platform == ef.PROVIDER and (
                        number := ef.identifier(card.url)
                    ):
                        ef_keys.setdefault(number, k)
                        if (
                            card.message in seen
                            and card.message not in ef_done
                            and card.ef_version < ef.VERSION
                            and ef.needs_recovery(card)
                        ):
                            ef_targets.setdefault(card.message, set()).add(number)
                    if (
                        card.platform == indeed.PROVIDER
                        and card.url.startswith(indeed.PREFIX)
                        and card.message in seen
                        and card.message not in indeed_done
                        and card.indeed_version < indeed.VERSION
                        and (not card.employer or not card.location)
                    ):
                        indeed_retry.add(card.message)
                    observations.setdefault(
                        coverage.fingerprint(card.message), [card.platform, "historic"]
                    )
                    if card.parser >= PARSER:
                        prior.setdefault(k, []).append(card)
                    if (
                        card.parser >= PARSER
                        and outcome.startswith(("Incomplete", "preliminary"))
                        and resolve(card.url)
                    ):
                        saved.append(card)
    # Empty observations are skipped at the current version but can be
    # reconsidered inside the normal search window on a future parser upgrade.
    # Rejected retries can have a message marker without any extracted postings.
    # Once evidence exists, only explicit revision retries may reopen a digest.
    for key in seen.copy():
        observation = observations.get(coverage.fingerprint(key))
        if observation and (
            (key not in extracted and observation[1] in {"sender", "subject"})
            or (key not in parsed and observation[1] in {"unsupported", "no_urls"})
        ):
            seen.discard(key)
    ef_retry = set(ef_targets)
    retry.update(ef_retry | indeed_retry | glassdoor_retry)
    messages, examined, errors = scan(
        home,
        seen - retry,
        retry=tuple(
            sorted(glassdoor_retry)
            + sorted(indeed_retry - glassdoor_retry)
            + sorted(ef_retry - indeed_retry - glassdoor_retry)
            + sorted(retry - ef_retry - indeed_retry - glassdoor_retry)
        ),
        coverage=coverage,
        prior=observations,
    )
    # A digest retry may include already complete siblings. Keep their
    # original observations and decisions, including other occurrences of
    # the same vacancy. A shared-parser retry still processes the whole mail.
    targeted = ef_retry & messages.keys() & parsed
    incomplete: set[str] = set()
    for m in targeted:
        messages[m] = [
            c
            for c in messages[m]
            if c.platform == ef.PROVIDER
            and ef.identifier(c.url) in ef_targets[m]
            and not c.conflict
            and not ef.needs_recovery(c)
        ]
        if {ef.identifier(c.url) for c in messages[m]} != ef_targets[m]:
            incomplete.add(m)
    # A transient read failure has no durable parser result. Keep the
    # previous no_urls marker for retries while retaining run error counts.
    for m in glassdoor_retry - messages.keys():
        coverage.observations.pop(coverage.fingerprint(m), None)
    # Check earlier clean observations too, including across bounded retry runs.
    fresh = set()
    for group in messages.values():
        for card in group:
            if card.platform == gd.PROVIDER and card.message in glassdoor_retry:
                card.glassdoor_recovered = True
            ref = reference(card.url)
            if card.platform == ef.PROVIDER and (number := ef.identifier(card.url)):
                ref = ef_keys.setdefault(number, ref)
            fresh.add(ref)
    saved = [
        c for c in saved if c.message not in retry and reference(c.url) not in fresh
    ]
    for k in sorted(fresh):
        saved.extend(prior.get(k, []))
    batch = Batch(
        messages,
        examined,
        errors,
        coverage=coverage,
        ef_keys=ef_keys,
        glassdoor_attempts=(glassdoor_retry & messages.keys())
        | {
            m
            for m, cards in messages.items()
            if any(c.glassdoor_version for c in cards)
            or coverage.observations.get(coverage.fingerprint(m))
            == [gd.PROVIDER, "no_urls"]
        },
        indeed_attempts=(indeed_retry & messages.keys())
        | {m for m, group in messages.items() if any(c.indeed_version for c in group)},
        ef_incomplete=incomplete,
        ef_attempts=(
            (ef_retry & messages.keys())
            | {m for m, group in messages.items() if any(c.ef_version for c in group)}
        )
        - incomplete,
        recovered=[
            c
            for c in saved
            if c.message not in messages
            or (
                c.message in targeted
                and c.platform == ef.PROVIDER
                and ef.identifier(c.url) not in ef_targets[c.message]
            )
        ],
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
                coverage=Coverage(status="worker unavailable"),
            )
        return Batch(
            {k: [Alert(**v) for v in cards] for k, cards in data["messages"].items()},
            data["examined"],
            data["errors"],
            [storage.restore(json.dumps(j)) for j in data["extra"]],
            coverage=Coverage(**data["coverage"])
            if "coverage" in data
            else Coverage(status="unavailable"),
            recovered=[Alert(**r) for r in data.get("recovered", [])],
            conflicts=set(data.get("conflicts", [])),
            ef_keys=data.get("ef_keys", {}),
            glassdoor_attempts=set(data.get("glassdoor_attempts", [])),
            indeed_attempts=set(data.get("indeed_attempts", [])),
            ef_incomplete=set(data.get("ef_incomplete", [])),
            ef_attempts=set(data.get("ef_attempts", [])),
            complete_boards={(s, b) for s, b in data.get("complete_boards", [])},
        )
    except Exception as exc:  # noqa: BLE001 - optional source must fail closed without logging content
        return Batch(
            issue="Gmail unavailable or timed out.",
            errors=1,
            coverage=Coverage(
                status="worker time limit"
                if isinstance(exc, (TimeoutError, subprocess.TimeoutExpired))
                else "worker unavailable"
            ),
        )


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
                    "coverage": asdict(result.coverage),
                    "ef_keys": result.ef_keys,
                    "glassdoor_attempts": sorted(result.glassdoor_attempts),
                    "indeed_attempts": sorted(result.indeed_attempts),
                    "ef_incomplete": sorted(result.ef_incomplete),
                    "ef_attempts": sorted(result.ef_attempts),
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
