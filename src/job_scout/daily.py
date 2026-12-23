"""Manual daily retrieval, digest and local-only follow-up commands."""

import argparse
import hashlib
import json
import sqlite3
import sys
import time
from collections import Counter
from collections.abc import Iterator, Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path

from job_scout import freshness, lifecycle, monitor, registry, storage
from job_scout.appointments import VERIFY, appointment
from job_scout.config import Company, load_companies
from job_scout.discovery import broaden, tags
from job_scout.eligibility import Assessment, Check, Status
from job_scout.expansion.options import Access
from job_scout.filtering import Decision, evaluate
from job_scout.models import FetchResult, JobPosting
from job_scout.preferences import Search, load_search
from job_scout.priority import Policy, local_policy
from job_scout.profile import Profile, load_profile
from job_scout.providers.common import valid_url
from job_scout.ranking import Fit
from job_scout.refinement import refine, refined_fit
from job_scout.retrieval import retrieve
from job_scout.screening import access_for, restrictions
from job_scout.views import Opportunity


@dataclass(frozen=True)
class Settings:
    profile: Profile
    search: Search
    policy: Policy
    signature: str
    timing: freshness.Freshness = freshness.DEFAULT
    access: Access = field(default_factory=Access)

    def assess(
        self, job: JobPosting, evidence: dict[str, str] | None = None
    ) -> Opportunity:
        decision = broaden(
            job, evaluate(job, self.search, borderline=True, actionable=True), evidence
        )
        fit = refined_fit(job, self.profile, self.search)
        if fit.score is not None and fit.score < self.profile.minimum_score:
            decision = replace(
                decision,
                exclusions=(*decision.exclusions, "below minimum technical score"),
            )
        return self.screen(job, decision, fit)

    def screen(self, job: JobPosting, decision: Decision, fit: Fit) -> Opportunity:
        """Apply the same practical checks in daily and interactive fit-v3 views."""
        status, signals = restrictions(job, self.access)
        practical = self.search
        # A future sponsorship need alone does not settle current authorization.
        if self.access.opt and any(
            c.rule == "sponsorship" and c.status == Status.INELIGIBLE
            for c in decision.eligibility.checks
        ):
            practical = replace(
                self.search,
                constraints=replace(self.search.constraints, needs_sponsorship=False),
            )
            fresh = evaluate(job, practical, borderline=True, actionable=True)
            decision = replace(
                decision,
                eligibility=fresh.eligibility,
                exclusions=tuple(
                    x
                    for x in decision.exclusions
                    if x != "hard constraint failed" or x in fresh.exclusions
                ),
            )
            signals["future sponsorship"] = (
                "No sponsorship. Verify current authorization, training and future continuation."
            )

        if status == "ineligible":
            decision = replace(
                decision,
                exclusions=(
                    *decision.exclusions,
                    "Explicit authorization conflict: " + ", ".join(signals),
                ),
            )
        row = refine(job, decision, fit, self.profile, practical, self.policy)
        if decision.exclusions:
            row = replace(row, reason=", ".join(decision.exclusions))
        if signals:
            auth = row.priority.authorization
            check = Check(
                "access evidence",
                Status.INELIGIBLE if status == "ineligible" else Status.UNKNOWN,
                "; ".join(f"{k}: {v}" for k, v in signals.items()),
            )
            auth = Assessment((*auth.checks, check))
            row = replace(row, priority=replace(row.priority, authorization=auth))
            if "future sponsorship" in signals and row.queue != "audit":
                row = replace(row, queue="review", reason=signals["future sponsorship"])
            if status == "ineligible":
                row = replace(row, queue="audit", reason=", ".join(decision.exclusions))
        return row


def load_settings(args: argparse.Namespace) -> Settings:
    profile = load_profile(args.profile)
    search = profile.search(load_search(args.search))
    policy = local_policy(args.priority, args.profile)
    access = access_for(args.profile)
    # No raw configuration in the database. Bump this tag if the pipeline changes.
    signature = hashlib.sha256(
        repr(
            ("daily-v3", "fit-v3", lifecycle.RULES, profile, search, policy, access)
        ).encode()
    ).hexdigest()
    return Settings(
        profile,
        search,
        policy,
        signature,
        freshness.load(getattr(args, "freshness", None)),
        access,
    )


def scan(
    company: Company,
    feed: FetchResult,
    counts: Counter[str],
) -> tuple[list[JobPosting], str, tuple[str, int, int, str]]:
    jobs: dict[str, JobPosting] = {}
    errors = list(feed.errors)
    invalid = feed.invalid_count
    for job in feed.jobs:
        if (
            job.source != company.provider
            or job.board_id != company.board_id
            or not job.job_id.strip()
            or not job.company.strip()
            or not job.title.strip()
            or not valid_url(job.url)
        ):
            invalid += 1
            continue
        if job.job_id in jobs:
            counts["duplicate rows"] += 1
            if jobs[job.job_id] != job:
                errors.append("Conflicting duplicate ID")
            continue
        jobs[job.job_id] = job
    status = feed.status
    if status == "complete" and (
        errors or invalid or feed.received_count != len(feed.jobs)
    ):
        status = "partial"
    warning = (
        ""
        if status == "complete"
        else f"{company.name} | {status} | invalid {invalid} | {', '.join(errors)}"
    )
    return (
        list(jobs.values()) if status != "failed" else [],
        warning,
        (status, feed.received_count, invalid, json.dumps(errors)),
    )


def describe(row: sqlite3.Row) -> str:
    job = storage.restore(row["posting"])
    state = (
        "possibly closed"
        if row["misses"] >= 2
        else "missing once"
        if row["misses"]
        else "active"
    )
    return f"#{row['id']} {job.company} | {job.title} | {job.location or 'Location unspecified'} | {row['queue']} | {state} | {row['feedback']} | {row['application']}"


def batches(
    db: sqlite3.Connection, companies: list[Company], offline: bool
) -> Iterator[tuple[Company, FetchResult]]:
    if not offline:
        scoped = []
        for company in companies:
            if company.provider == "smartrecruiters" or company.focused:
                keys = frozenset(
                    k
                    for (k,) in db.execute(
                        "SELECT external_id FROM jobs WHERE source=? AND board=? AND misses<2",
                        (company.provider, company.board_id),
                    )
                )
                company = replace(company, tracked_ids=keys)
            scoped.append(company)
        from job_scout.expansion.boards import scope as focus

        for company, feed in retrieve(scoped):
            yield company, focus(company, feed)
        return
    for company in companies:
        jobs = tuple(
            storage.restore(r[0])
            for r in db.execute(
                "SELECT posting FROM jobs WHERE source=? AND board=? AND misses=0 ORDER BY id",
                (company.provider, company.board_id),
            )
        )
        yield company, FetchResult(jobs, "complete", len(jobs), 0)


def daily(
    db: sqlite3.Connection,
    companies: list[Company],
    settings: Settings,
    offline: bool,
    *,
    first_scan: bool = False,
    pool: ProcessPoolExecutor | None = None,
) -> tuple[str, int]:
    mode = "rescore" if offline else "daily"
    with db:
        companies = registry.register(db, companies)
    if not companies:
        raise ValueError("No active public boards.")
    scope = hashlib.sha256(
        repr((mode, settings.signature, companies, settings.timing)).encode()
    ).hexdigest()
    prior = db.execute("""SELECT r.id,r.started,c.signature FROM runs r JOIN checkpoints c ON c.run=r.id
        WHERE r.digest IS NULL ORDER BY r.id DESC LIMIT 1""").fetchone()
    run: int | None = None
    started = storage.now()
    done: set[tuple[str, str]] = set()
    if prior:
        if prior["signature"] == scope:
            run, started = prior["id"], prior["started"]
            done.update(
                tuple(r)
                for r in db.execute(
                    "SELECT source,board FROM checkpoints WHERE run=?", (run,)
                )
            )
        else:
            with db:
                # Preserve the committed observations and pending digest across a scope change.
                previous = db.execute(
                    "SELECT mode FROM runs WHERE id=?", (prior["id"],)
                ).fetchone()[0]
                count = db.execute(
                    "SELECT count(*) FROM checkpoints WHERE run=?", (prior["id"],)
                ).fetchone()[0]
                partial, _ = digest_for_run(
                    db, prior["id"], previous, prior["started"], count, interrupted=True
                )
                db.execute(
                    "UPDATE runs SET digest=?, incomplete=1 WHERE id=?",
                    (
                        "Interrupted before configuration or mode changed. Completed boards only.\n"
                        + partial,
                        prior["id"],
                    ),
                )
                print(
                    f"Previous partial digest saved to run #{prior['id']}.",
                    file=sys.stderr,
                )
    remaining = [c for c in companies if (c.provider, c.board_id) not in done]
    clock = time.monotonic()
    if first_scan:
        from job_scout.expansion.boards import cached

        if offline or any(
            db.execute(
                "SELECT 1 FROM scans WHERE source=? AND board=? LIMIT 1",
                (c.provider, c.board_id),
            ).fetchone()
            for c in remaining
        ):
            raise ValueError("Only use fresh validation feeds for new boards")
        streams = cached(remaining)
    else:
        streams = batches(db, remaining, offline)
    for position, (company, feed) in enumerate(streams, 1):
        if sys.stderr.isatty():
            print(
                f"[{position + len(done)}/{len(companies)}] {company.name} ({time.monotonic() - clock:.1f}s)",
                file=sys.stderr,
            )
        counts: Counter[str] = Counter()
        updates: list[str] = []
        entries = []
        jobs, warning, scan_values = scan(company, feed, counts)
        parallel = {}
        if pool and first_scan:
            parallel = dict(
                zip(
                    (j.job_id for j in jobs),
                    pool.map(settings.assess, jobs, chunksize=4),
                    strict=True,
                )
            )
        prepared = []
        for job in jobs:
            old = storage.find(db, job)
            digest = storage.fingerprint(job)
            needs_score = (
                old is None
                or digest != old["content_hash"]
                or settings.signature != old["settings"]
            )
            evidence = tags(job) if needs_score else {}
            prepared.append(
                (
                    job,
                    old,
                    digest,
                    (parallel.get(job.job_id) or settings.assess(job, evidence))
                    if needs_score
                    else None,
                    evidence,
                )
            )
        with db:
            if run is None:
                run = db.execute(
                    "INSERT INTO runs(started,mode) VALUES(?,?)", (started, mode)
                ).lastrowid
                assert run is not None
            if not offline:
                db.execute(
                    "INSERT INTO scans VALUES(?,?,?,?,?,?,?)",
                    (run, company.provider, company.board_id, *scan_values),
                )
            for job, old, digest, row, evidence in prepared:
                key, event = storage.record(
                    db, run, job, old, row, settings.signature, digest, offline=offline
                )
                counts[event] += 1
                if row is None:
                    if event == "reopened" and old and old["queue"] != "audit":
                        entries.append((key, event))
                    continue
                registry.observe(
                    db,
                    key,
                    job,
                    evidence,
                    old["last_seen"] if offline and old else storage.now(),
                )
                if old and (
                    old["feedback"] != "unseen" or old["application"] != "none"
                ):
                    counts["tracked"] += 1
                    if (
                        event in ("changed", "reopened")
                        and old["feedback"] not in lifecycle.PAUSED
                    ):
                        updates.append(
                            f"#{key} [{event}] {job.company} | {job.title} | {old['feedback']} | {old['application']}"
                        )
                    continue
                if row.queue == "audit":
                    continue
                if (
                    not offline
                    and event == "rescored"
                    and old
                    and old["queue"] == row.queue
                ):
                    continue
                entries.append((key, event))
            if not offline and not warning:
                counts["possibly closed"] += storage.missing(
                    db, run, company.provider, company.board_id
                )
            db.execute(
                "INSERT INTO checkpoints VALUES(?,?,?,?,?)",
                (
                    run,
                    scope,
                    company.provider,
                    company.board_id,
                    json.dumps([counts, warning, updates, entries]),
                ),
            )
    assert run is not None
    with db:
        return digest_for_run(db, run, mode, started, len(companies), settings.timing)


def digest_for_run(
    db: sqlite3.Connection,
    run: int,
    mode: str,
    started: str,
    total: int,
    timing: freshness.Freshness = freshness.DEFAULT,
    *,
    interrupted: bool = False,
) -> tuple[str, int]:
    counts: Counter[str] = Counter()
    alerts = []
    updates = []
    candidates: dict[int, str] = {}
    for record in db.execute(
        "SELECT summary FROM checkpoints WHERE run=? ORDER BY source,board", (run,)
    ):
        stats, warning, changes, batch = json.loads(record[0])
        counts.update(stats)
        if warning:
            alerts.append(warning)
        updates.extend(changes)
        for entry in batch:
            # A pre-V-F interrupted scan stored rendered lines alongside its IDs.
            key, event = entry if len(entry) == 2 else entry[3:5]
            candidates[key] = event
    groups, links = registry.link(db)
    blocked = tracked_groups(db, groups)
    known = {
        groups[r[0]]
        for r in db.execute(
            """SELECT id FROM jobs WHERE misses=0 AND queue!='audit'
        AND NOT EXISTS(SELECT 1 FROM events WHERE job=jobs.id AND run=?)""",
            (run,),
        )
        if r[0] in groups
    }
    selected = ordered(
        db,
        candidates,
        groups,
        blocked,
        known if mode == "daily" else set(),
        timing,
        datetime.fromisoformat(storage.now()),
    )
    lines = [
        f"Job Scout | {mode} #{run} | {started} | fit-v3",
        f"Boards {total} | incomplete {len(alerts)}",
        " | ".join(
            f"{key} {counts[key]}"
            for key in (
                "new",
                "changed",
                "reopened",
                "unchanged",
                "rescored",
                "possibly closed",
                "duplicate rows",
                "tracked",
            )
        ),
    ]
    invitations = (
        lifecycle.second(db, groups, announce=True)
        if mode == "daily" and not interrupted
        else []
    )
    if mode == "daily" and not alerts and not interrupted:
        active = {
            r[0]: "cached"
            for r in db.execute(
                """SELECT jobs.id FROM jobs JOIN sources USING(source,board)
        JOIN scans USING(source,board)
        WHERE scans.run=? AND misses=0 AND queue!='audit' AND sources.status='active' AND access='public'""",
                (run,),
            )
        }
        ranked = available(
            db, active, groups, timing, datetime.fromisoformat(storage.now())
        )
        lines.append(monitor.report(db, groups, ranked, run=run))
    lines.extend(render(selected))
    if invitations:
        lines.extend(["", "Second Look", *invitations])
    if updates:
        lines.extend(["\nChanges to tracked jobs", *updates])
    if links:
        lines.append("\nPossible cross-provider duplicates by verified key (local IDs)")
        lines.extend(sorted(links))
    if alerts:
        lines.extend(["\nIncomplete boards — missing postings left unchanged", *alerts])
    text = "\n".join(lines)
    db.execute(
        "UPDATE runs SET digest=?,incomplete=? WHERE id=?", (text, len(alerts), run)
    )
    db.execute("DELETE FROM checkpoints WHERE run=?", (run,))
    return text, int(bool(alerts))


@dataclass(frozen=True)
class Listing:
    key: int
    queue: str
    base: float
    recency: freshness.Recency
    technical: tuple[float, float, int, str]
    content: list[str]

    def order(self) -> tuple[str, float, float, tuple[float, float, int, str], int]:
        return (
            self.queue,
            -round(self.base + self.recency.bonus, 6),
            -self.base,
            self.technical,
            self.key,
        )


def listings(
    db: sqlite3.Connection,
    candidates: dict[int, str],
    timing: freshness.Freshness,
    as_of: datetime,
    search: Search | None = None,
) -> list[Listing]:
    result = []
    search = search or Search()
    for key, event in candidates.items():
        row = db.execute(
            "SELECT * FROM jobs JOIN publication ON id=job WHERE id=?", (key,)
        ).fetchone()
        if not row or row["queue"] == "audit" or row["misses"]:
            continue
        job = storage.restore(row["posting"])
        rule = appointment(job, search)
        if rule.action == "exclude":
            continue
        data = json.loads(row["assessment"])
        fit, priority = data["fit"], data["priority"]
        auth = Assessment(
            tuple(Check(**check) for check in priority["authorization"]["checks"])
        )
        recency = freshness.assess(row, as_of, timing)
        value = priority["value"] or 0
        technical = (
            -fit["score"],
            -fit["coverage"],
            -sum(len(c["matches"]) for c in fit["components"].values()),
            job.job_id,
        )
        content = [
            f"#{key} [{event}] {job.company} | {job.title} | {job.location or 'Location unspecified'}",
            f"  Fit {fit['score']} | priority {priority['value']} | authorization {auth.status}",
            f"  {recency.detail} | ordering bonus +{recency.bonus:g}",
            f"  Geography ×{priority['geo']['factor']:g} — {priority['geo']['reason']}",
            f"  {data['reason']}",
            f"  {job.url}",
        ]
        verify = rule.action == "verify" or any(
            n.startswith(VERIFY) for n in data.get("decision", {}).get("notes", [])
        )
        if rule.action == "verify" and rule.reason not in data["reason"]:
            content.insert(-1, "  " + rule.reason)
        result.append(
            Listing(
                key,
                "review" if verify else "asap" if recency.asap else row["queue"],
                value,
                recency,
                technical,
                content,
            )
        )
    return sorted(result, key=Listing.order)


def ordered(
    db: sqlite3.Connection,
    candidates: dict[int, str],
    groups: dict[int, int],
    blocked: set[int],
    known: set[int],
    timing: freshness.Freshness,
    as_of: datetime,
    search: Search | None = None,
) -> dict[str, list[list[str]]]:
    selected: dict[str, list[list[str]]] = {"asap": [], "priority": [], "review": []}
    for item in listings(db, candidates, timing, as_of, search):
        group = groups[item.key]
        if group in blocked or (candidates[item.key] == "new" and group in known):
            continue
        blocked.add(group)
        selected[item.queue].append(item.content)
    return selected


def render(selected: dict[str, list[list[str]]]) -> list[str]:
    lines = [
        "[new] means newly discovered. Publication age uses employer evidence only."
    ]
    for queue, title in (
        ("asap", "Apply ASAP"),
        ("priority", "Priority applications"),
        ("review", "Worth reviewing"),
    ):
        lines.append(f"\n{title} ({len(selected[queue])})")
        for content in selected[queue]:
            lines.extend(content)
    return lines


def tracked_groups(db: sqlite3.Connection, groups: dict[int, int]) -> set[int]:
    """Suppress entire verified identities, preserving each source record."""
    seen = lifecycle.historical(db, groups)
    seen.update(
        groups[k]
        for (k,) in db.execute(
            "SELECT id FROM jobs WHERE feedback!='unseen' OR application!='none'"
        )
        if k in groups
    )
    return seen


def available(
    db: sqlite3.Connection,
    candidates: dict[int, str],
    groups: dict[int, int],
    timing: freshness.Freshness,
    as_of: datetime,
    search: Search | None = None,
) -> list[tuple[int, str]]:
    seen = tracked_groups(db, groups)
    result = []
    for item in listings(db, candidates, timing, as_of, search):
        group = groups[item.key]
        if group not in seen:
            seen.add(group)
            result.append((item.key, item.queue))
    return result


def current(
    db: sqlite3.Connection,
    companies: list[Company],
    timing: freshness.Freshness,
    search: Search | None = None,
    *,
    monitor_only: bool = False,
) -> str:
    allowed = {(c.provider, c.board_id) for c in companies}
    candidates = {
        r["id"]: "cached"
        for r in db.execute("""SELECT id,source,board FROM jobs JOIN sources USING(source,board)
        WHERE misses=0 AND queue!='audit' AND status='active' AND access='public'""")
        if (r["source"], r["board"]) in allowed
    }
    groups, _ = registry.link(db, persist=False)
    blocked = tracked_groups(db, groups)
    stamp = storage.now()
    if monitor_only:
        ranked = available(
            db, candidates, groups, timing, datetime.fromisoformat(stamp), search
        )
        return (
            monitor.report(db, groups, ranked, detail=True)
            + "\nSecond Look\n"
            + ("\n".join(lifecycle.second(db, groups)) or "None pending.")
        )
    selected = ordered(
        db,
        candidates,
        groups,
        blocked,
        set(),
        timing,
        datetime.fromisoformat(stamp),
        search,
    )
    return "\n".join(
        [f"Current cached recommendations | {stamp} | fit-v3", *render(selected)]
    )


def history(db: sqlite3.Connection, args: argparse.Namespace) -> str:
    if getattr(args, "feedback_summary", False):
        groups = registry.link(db, persist=False)[0]
        return lifecycle.summary(db, groups)
    tracker = {
        k: f" | tracker row {n} | {stage}"
        for k, n, stage in db.execute(
            "SELECT job,sheet_row,stage FROM historical_apps WHERE job IS NOT NULL"
        )
    }
    if args.id is None:
        rows = db.execute("SELECT * FROM jobs ORDER BY id")
        return (
            "\n".join(
                describe(r) + tracker.get(r["id"], "")
                for r in rows
                if (
                    not args.tracked
                    or r["id"] in tracker
                    or r["feedback"] != "unseen"
                    or r["application"] != "none"
                )
                and (not args.queue or args.queue == r["queue"])
            )
            or "No matching postings."
        )
    row = db.execute("SELECT * FROM jobs WHERE id=?", (args.id,)).fetchone()
    if not row:
        raise ValueError("Unknown local posting ID.")
    job = storage.restore(row["posting"])
    evidence = json.loads(row["assessment"])
    publication = db.execute(
        "SELECT p.*,j.queue FROM publication p JOIN jobs j ON p.job=j.id WHERE job=?",
        (args.id,),
    ).fetchone()
    lines = [
        describe(row) + tracker.get(args.id, ""),
        freshness.assess(
            publication, datetime.fromisoformat(storage.now()), freshness.load()
        ).detail,
        f"Employer modified {publication['modified'] or 'unknown'}",
        job.url,
        f"First seen {row['first_seen']} | last seen {row['last_seen']}",
        evidence["reason"],
        f"Career stage: {evidence['priority']['level']['reason']}",
        f"Geography: {evidence['priority']['geo']['reason']}",
        f"Fit {evidence['fit']['score']} | priority {evidence['priority']['value']}",
    ]
    for event in db.execute("SELECT * FROM events WHERE job=? ORDER BY id", (args.id,)):
        previous = storage.restore(event["snapshot"]).title if event["snapshot"] else ""
        lines.append(
            f"{event['at']} | {event['kind']} | {previous} {event['note'] or ''}".rstrip()
        )
    if args.details:
        for entry in db.execute(
            "SELECT at,action,reason,origin FROM decisions WHERE job=? ORDER BY id",
            (args.id,),
        ):
            lines.append(
                f"{entry['at']} | {entry['origin']} | {entry['action']} | {entry['reason'] or 'unspecified'}"
            )
        for ev in db.execute(
            "SELECT at,model,rules,change,queue,json_extract(technical,'$.score') score FROM evaluations WHERE job=? ORDER BY id",
            (args.id,),
        ):
            lines.append(
                f"{ev['at']} | {ev['model']} | {ev['rules']} | {ev['change']} | {ev['queue']} | fit {ev['score']}"
            )
        lines.extend(
            [job.description or "", json.dumps(evidence, indent=2, ensure_ascii=False)]
        )
    return "\n".join(lines)


def due(
    db: sqlite3.Connection, companies: list[Company], now: datetime
) -> list[Company]:
    """Keep active boards daily. Recheck quiet or failed expansion sources every third day."""
    recent = {
        (p, b): (stamp, status, n)
        for p, b, stamp, status, n in db.execute("""
    SELECT s.source,s.board,r.started,s.status,s.received FROM scans s JOIN runs r ON s.run=r.id
    WHERE s.run=(SELECT max(t.run) FROM scans t WHERE t.source=s.source AND t.board=s.board)""")
    }
    result = []
    for c in companies:
        last = recent.get((c.provider, c.board_id))
        if c.focused and last:
            age = (now - datetime.fromisoformat(last[0])).total_seconds()
            if age < (20 if last[1] == "complete" and last[2] else 68) * 3600:
                continue
        result.append(c)
    return result


def main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(prog="python -m job_scout")
    commands = parser.add_subparsers(dest="command", required=True)
    search = commands.add_parser("daily", help="Scan once and display a local digest")
    for name in ("config", "profile", "search"):
        search.add_argument(
            "--" + name, type=Path, default=Path("private") / (name + ".toml")
        )
    search.add_argument(
        "--sync-leads",
        action="store_true",
        help="Sync after successful discovery once initialized",
    )
    search.add_argument("--priority", type=Path)
    search.add_argument("--freshness", type=Path)
    mode = search.add_mutually_exclusive_group()
    mode.add_argument(
        "--due", action="store_true", help="Defer recently checked expansion boards"
    )
    mode.add_argument(
        "--monitor",
        action="store_true",
        help="Current local coverage, feedback and stability",
    )
    mode.add_argument(
        "--current",
        action="store_true",
        help="Order all cached active recommendations as of now",
    )
    mode.add_argument(
        "--rescore", action="store_true", help="Reassess cached active jobs offline"
    )
    mode.add_argument(
        "--last", action="store_true", help="Replay last live digest offline"
    )
    commands.add_parser("registry", help="List local source health").add_argument(
        "--coverage", action="store_true"
    )
    track = commands.add_parser(
        "track", help="Record local feedback or application progress"
    )
    track.add_argument("id", type=int)
    track.add_argument("--feedback", choices=storage.FEEDBACK)
    track.add_argument("--application", choices=storage.APPLICATION)
    track.add_argument("--note")
    track.add_argument("--reason", choices=lifecycle.REASONS)
    commands.add_parser(
        "second-look", help="Inspect outstanding reconsideration evidence"
    )
    log = commands.add_parser("history", help="Inspect stored jobs or one posting")
    log.add_argument("id", type=int, nargs="?")
    log.add_argument("--feedback-summary", action="store_true")
    log.add_argument("--tracked", action="store_true")
    log.add_argument("--queue", choices=("priority", "review", "audit"))
    log.add_argument("--details", action="store_true")
    args = parser.parse_args(argv)
    status = 0
    try:
        if args.command == "daily" and (args.current or args.monitor):
            with storage.database() as db:
                output = current(
                    db,
                    load_companies(args.config),
                    freshness.load(args.freshness),
                    load_search(args.search) if args.search.exists() else Search(),
                    monitor_only=args.monitor,
                )
        elif args.command == "daily" and not args.last:
            companies = load_companies(args.config)
            settings = load_settings(args)
            with storage.database(create=not args.rescore) as db:
                if (
                    args.due
                    and not db.execute(
                        "SELECT 1 FROM runs WHERE digest IS NULL"
                    ).fetchone()
                ):
                    companies = due(
                        db, companies, datetime.fromisoformat(storage.now())
                    )
                    if not companies:
                        print("No boards due.")
                        return 0
                output, status = daily(db, companies, settings, args.rescore)
        else:
            with storage.database() as db:
                if args.command == "second-look":
                    output = (
                        "\n".join(
                            lifecycle.second(db, registry.link(db, persist=False)[0])
                        )
                        or "No pending Second Look items."
                    )
                elif args.command == "registry" and args.coverage:
                    output = registry.coverage(db)
                elif args.command == "registry":
                    output = "\n".join(
                        f"{r['official_name']} | {r['source']}/{r['board']} | {r['status']} {r['access']} | {r['latest']} | last complete {r['last_success']} | incomplete {r['failures']} | {r['careers_url'] or 'unverified'}"
                        for r in db.execute(
                            "SELECT * FROM health ORDER BY official_name"
                        )
                    )
                elif args.command == "daily":
                    row = db.execute(
                        "SELECT digest,incomplete FROM runs WHERE mode='daily' AND digest IS NOT NULL ORDER BY id DESC LIMIT 1"
                    ).fetchone()
                    if not row:
                        raise ValueError("No completed daily run.")
                    output, status = row[0], int(bool(row[1]))
                else:
                    if args.command == "track":
                        storage.track(
                            db,
                            args.id,
                            args.feedback,
                            args.application,
                            args.note,
                            reason=args.reason,
                        )
                        args.details = False
                    output = history(db, args)
    except (OSError, sqlite3.Error, ValueError) as exc:
        parser.error(str(exc))
    print("".join(c for c in output if c.isprintable() or c == "\n"))
    if (
        args.command == "daily"
        and args.sync_leads
        and not any((args.rescore, args.current, args.monitor, args.last, status))
    ):
        from job_scout.sheets.cli import main as sheets

        try:
            if sheets(["sync"], daily_only=True):
                print(
                    "Local search saved. Sheets sync needs attention.", file=sys.stderr
                )
        except Exception as exc:  # noqa: BLE001 - external service cannot invalidate discovery
            print(
                f"Local search saved. Sheets failed ({type(exc).__name__}).",
                file=sys.stderr,
            )
    return status
