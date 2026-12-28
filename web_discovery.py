"""On-demand live search worker. Run with the Legacy environment, never its daily writer."""

import argparse
import fcntl
import hashlib
import json
import sqlite3
import time
from collections import Counter
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

import gmail_discovery
import lead_recovery as recovery
import web_archives
import web_enrichment as enrichment
import web_reconsider as retry
import web_shadow
from application_bank import DATABASE
from gmail_alerts import combine, valid_title
from job_scout import daily, storage
from job_scout.config import Company, load_companies
from job_scout.models import JobPosting
from job_scout.posting_identity import name, role, urls
from job_scout.retrieval import retrieve
from job_scout.skills.market import quality
from job_scout.views import Opportunity
from lead_bank import (
    HEADERS,
    LEADS,
    Lead,
    Submissions,
    lead_group,
    protections,
    queues,
    ranking_key,
    selection,
)

RECONSIDER = True
BOARD_FILE = Path(__file__).with_name("web_boards.toml")


def readonly(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)


def identities(
    source: str, board: str, external: str, employer: str, title: str, req: str | None
) -> set[str]:
    keys = {json.dumps([source, board, external])}
    if req and valid_requisition(req):
        keys.add(json.dumps([*name(employer, title), req.strip()]))
    return keys


def valid_requisition(req: str | None) -> bool:
    return req is not None and req.strip().casefold() not in {
        "",
        "unknown",
        "n/a",
        "none",
        "tbd",
        "-",
        "0",
    }


def posting_keys(job: JobPosting) -> set[str]:
    return identities(
        job.source, job.board_id, job.job_id, job.company, job.title, job.requisition_id
    ) | {storage.canonical(job.url)}


def legacy_index(db: sqlite3.Connection) -> set[str]:
    known = set()
    for source, board, external, url, company, title, req in db.execute("""
        SELECT source,board,external_id,canonical,json_extract(posting,'$.company'),
        json_extract(posting,'$.title'),json_extract(posting,'$.requisition_id') FROM jobs"""):
        known.add(url)
        known.update(identities(source, board, external, company, title, req))
    return known


def new_lead(
    row: Opportunity, key: int, signature: str, retrieved_at: datetime
) -> Lead:
    job = row.job
    if not job.description or not job.description.strip():
        raise ValueError("Cannot persist a lead without its description")
    return dict.fromkeys(HEADERS, "") | {
        "Job Scout ID": str(key),
        "First discovered": datetime.now(UTC).date().isoformat(),
        "Employer": job.company,
        "Job title": job.title,
        "Location": job.location or "",
        "Application URL": job.url,
        "Fit version": row.fit.version,
        "Technical fit": str(row.fit.score),
        "Application priority": str(row.priority.value),
        "Queue": row.queue.capitalize(),
        "Application queue": "High priority"
        if row.queue == "priority"
        else "Worth reviewing",
        "Lead status": "New",
        "Web settings": signature,
        "Original description": job.description,
        "Description SHA-256": hashlib.sha256(
            job.description.encode("utf-8")
        ).hexdigest(),
        "Source": job.source,
        "Source board ID": job.board_id,
        "Source job ID": job.job_id,
        "Source requisition ID": job.requisition_id or "",
        "Retrieved UTC": retrieved_at.isoformat(),
        "Source keys": json.dumps(sorted(posting_keys(job))),
    }


def lead_index(db: sqlite3.Connection, known: set[str]) -> int:
    key = 0
    for existing, raw in db.execute("SELECT job_id,fields FROM leads"):
        key = min(existing, key)
        fields = json.loads(raw)
        known.update(urls(fields.get("Application URL") or ""))
        known.update(json.loads(fields.get("Source keys", "[]")))
    return key


def existing_input(db: sqlite3.Connection, lead: Lead) -> dict[str, object] | None:
    """Require the same posting and comparable saved fit, or leave its slot alone."""
    try:
        key = int(lead["Job Scout ID"])
        fit = float(lead["Technical fit"])
        if key < 0 or lead.get("Prior automatic archive"):
            body = lead["Original description"]
            if (
                lead.get("Fit version") != "fit-v3"
                or hashlib.sha256(body.encode()).hexdigest()
                != lead["Description SHA-256"]
            ):
                return None
        else:
            row = db.execute(
                "SELECT posting,assessment FROM jobs WHERE id=?", (key,)
            ).fetchone()
            if not row:
                return None
            job = json.loads(row[0])
            stored = json.loads(row[1])["fit"]
            if (
                stored["version"] != "fit-v3"
                or stored["score"] != fit
                or job["company"] != lead["Employer"]
                or job["title"] != lead["Job title"]
                or storage.canonical(job["url"]) not in urls(lead["Application URL"])
            ):
                return None
            body = job["description"]
        if body and 0 <= fit <= 100:
            return {"description": body, "fit": fit, "version": "fit-v3"}
    except (ValueError, KeyError, TypeError, sqlite3.Error):
        return None
    return None


def inference_failure(raw: str) -> bool:
    if web_shadow.ordering_score(raw) is not None:
        return False
    try:
        return json.loads(raw).get("fallback") not in {
            "invalid description",
            "no qualification groups",
            "incompatible fit score",
        }
    except (ValueError, AttributeError, TypeError):
        return True


def discover(
    legacy: Path,
    applications: Path,
    leads: Path,
    companies: list[Company],
    settings: daily.Settings,
) -> dict[str, int | list[str]]:
    # A process-scoped advisory lock is released even if the UI times out.
    with leads.with_suffix(".discovery.lock").open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {"busy": 1}
        return _discover(legacy, applications, leads, companies, settings)


def _discover(
    legacy: Path,
    applications: Path,
    leads: Path,
    companies: list[Company],
    settings: daily.Settings,
) -> dict[str, int | list[str]]:
    start = time.monotonic()
    errors: list[str] = []
    configured = {(c.provider, c.board_id): c for c in companies if not c.focused}
    with closing(readonly(legacy)) as db:
        allowed = set(
            db.execute(
                "SELECT source,board FROM sources WHERE status='active' AND mechanism='public_board' AND access='public' AND restrictions=''"
            )
        )
        selected = []
        # The allowlist selects identities only. Keep the private registry's metadata.
        for board in load_companies(BOARD_FILE):
            board_key = (board.provider, board.board_id)
            if board_key in allowed and board_key in configured:
                selected.append(configured[board_key])
            else:
                errors.append(f"{board_key[1]} unavailable or restricted")
        known = legacy_index(db)
        signature = (
            retry.context(legacy, db, settings) if RECONSIDER else settings.signature
        )
        untouched = retry.retryable(db) if RECONSIDER else {}
        historical: dict[int, str] = {}
        tokens: dict[int, str] = {}
        if any(r[1] == "id" for r in db.execute("PRAGMA table_info(jobs)")):
            for k, source, board, external, url in db.execute(
                "SELECT id,source,board,external_id,canonical FROM jobs"
            ):
                if source in recovery.DIRECT:
                    historical[k] = url
                    tokens[k] = json.dumps([source, board, external])
        active = queues(leads.resolve(), applications)
        previous = active["Priority"] + active["Review"]
        eligible = [
            (ranking_key(r), post)
            for r in previous
            if r.get("Evaluation") != "preliminary"
            and (post := existing_input(db, r)) is not None
        ]
    history = Submissions.load(applications)
    known.update(history.links)
    with closing(readonly(leads)) as local:
        lead_index(local, known)
        history = protections(local, history)
        evidence = web_archives.checks(legacy.parent)
        archives = web_archives.Archives(local, tokens, evidence)
        known.update(archives.index)
    reconsidered: dict[str, str] = {}
    complete: set[tuple[str, str]] = set()
    examined = skipped = 0
    candidates: list[tuple[Opportunity, datetime]] = []
    processed: set[str] = set()
    received: list[tuple[JobPosting, datetime]] = []
    # Fetch before taking a write lock. Never evaluate cached Legacy postings.
    for company, feed in retrieve(selected):
        retrieved_at = datetime.now(UTC)
        counts: Counter[str] = Counter()
        jobs, warning, info = daily.scan(company, feed, counts)
        examined += feed.received_count
        skipped += counts["duplicate rows"]
        if warning:
            errors.append(f"{company.name}: {info[0]} feed ({info[2]} invalid)")
        else:
            complete.add((company.provider, company.board_id))
        received.extend((job, retrieved_at) for job in jobs)
    web = {k for posting, _ in received for k in posting_keys(posting)}
    alerts = gmail_discovery.optional(
        legacy,
        leads,
        [c for k, c in configured.items() if k in allowed and c not in selected],
        start,
    )
    submitted_refs: set[str] = set()
    if alerts:
        for feed_job, _ in received:
            if ref := alerts.match(feed_job):
                alerts.overlaps.add(ref)
        if alerts.issue:
            errors.append(alerts.issue)
        alerts.mark_known(known)
        for k, cards in alerts.links.items():
            card = combine(cards)
            if k not in alerts.conflicts and history.matches(
                card.employer, card.title, {k, storage.canonical(card.url)}
            ):
                submitted_refs.add(k)
                alerts.outcomes[k] = "application duplicate"
        received.extend((job, datetime.now(UTC)) for job in alerts.extra)
        complete.update(alerts.complete_boards)
    replay = None
    waiting: list[Lead] = []
    hidden: list[Lead] = []
    if RECONSIDER:
        with closing(readonly(leads)) as local:
            replay = retry.Replay(local)
            reserved = retry.existing_roles(local)
            waiting = replay.waiting(local, alerts, history, settings, reserved.copy())
            hidden = [
                row
                for group, row in selection(local, history)
                if group == "Other" and retry.hidden(row)
            ]
    candidates_for_matching = (
        [recovery.indeed_candidate(r, alerts, history, settings) for r in previous]
        if alerts
        else previous
    )
    plans, blocked = enrichment.plan(
        candidates_for_matching + hidden,
        [job for job, _ in received],
        configured,
        complete,
        history,
    )
    # Excluded alerts can supply provenance but never block unrelated new feed jobs.
    matches, _ = (
        enrichment.plan(
            waiting, [j for j, _ in received], configured, complete, history
        )
        if waiting
        else ({}, set())
    )
    for token in plans.keys() | blocked:
        matches.pop(token, None)
    if alerts:
        for j in alerts.extra:
            token = enrichment.identity(j)
            if token in matches and matches[token].confidence == "high":
                matches.pop(token)
    # Mail-only lookups return a filtered feed and cannot prove uniqueness.
    if alerts:
        blocked.update(
            enrichment.identity(j)
            for j in alerts.extra
            if (candidate := plans.get(enrichment.identity(j)))
            and candidate.confidence == "high"
        )
    # Only a complete current board may revive an untouched Legacy machine exclusion.
    # Existing Web records have their own update and archive paths.
    retry_tokens = set()
    if replay:
        for posting, _ in received:
            token = enrichment.identity(posting)
            if (
                token in untouched
                and (untouched[token] or token in matches)
                and (posting.source, posting.board_id) in complete
                and token in web
                and quality(posting.description) == "usable"
                and role(posting.company, posting.title) not in reserved
                and not posting_keys(posting).intersection(archives.index)
            ):
                retry_tokens.add(token)
    for job, retrieved_at in received:
        ref = alerts.match(job) if alerts else ""
        keys = posting_keys(job)
        token = enrichment.identity(job)
        plan = plans.get(token)
        reopening = None if plan else archives.match(job, complete, history)
        match = None if reopening else matches.get(token)
        retry_known = token in retry_tokens
        if (
            token in processed
            or token in blocked
            or (
                plan
                and plan.unchanged(
                    job,
                    signature if retry.hidden(plan.original) else settings.signature,
                )
            )
            or ref in submitted_refs
            or (keys & known and not plan and not reopening and not retry_known)
            or history.matches(job.company, job.title, keys)
        ):
            skipped += 1
            if alerts and ref:
                alerts.outcomes[ref] = (
                    "application duplicate"
                    if ref in submitted_refs
                    or history.matches(job.company, job.title, keys)
                    else "known"
                )
            continue
        if not job.description or not job.description.strip():
            errors.append(f"{job.company}: missing description")
            continue
        fingerprint = (
            retry.digest(
                signature,
                storage.fingerprint(job),
                match.original["Posting key"] if match else None,
                match.confidence if match else None,
            )
            if replay
            else ""
        )
        if (
            replay
            and not plan
            and not reopening
            and replay.cache.get("feed:" + token) == (fingerprint, "unselected")
        ):
            skipped += 1
            continue
        processed.add(token)
        try:
            result = settings.assess(job)
            if reopening:
                reconsidered[token] = reopening["Job Scout ID"]
        except Exception:
            if plan or reopening or match:
                errors.append("Employer assessment unavailable; previous lead retained")
                continue
            if not alerts or job not in alerts.extra:
                raise
            alerts.errors += 1
            continue
        if alerts and ref and result.fit.score is not None:
            alerts.enriched.add(ref)
            alerts.outcomes[ref] = result.queue or "evaluated"
        if (
            (result.queue in ("priority", "review") or plan)
            and result.fit.score is not None
            and result.priority.value is not None
        ):
            candidates.append((result, retrieved_at))
        elif replay and not reopening and not plan:
            replay.pending["feed:" + token] = (fingerprint, "unselected")
    changed = {
        plans[enrichment.identity(r.job)].original["Job Scout ID"]
        for r, _ in candidates
        if enrichment.identity(r.job) in plans
        and not retry.hidden(plans[enrichment.identity(r.job)].original)
    }
    replacing = {ranking_key(r) for r in previous if r["Job Scout ID"] in changed}
    eligible = [(k, v) for k, v in eligible if k not in replacing]
    # Classifications are final before optional inference. Never hold a lock on SQLite while scoring.
    shadows = web_shadow.batch(
        legacy,
        [
            {
                "description": row.job.description,
                "fit": row.fit.score,
                "version": row.fit.version,
            }
            for row, _ in candidates
        ]
        + [post for _, post in eligible],
    )
    scores: dict[str, float] = {}
    for (ranking_id, _), raw in zip(eligible, shadows[len(candidates) :], strict=True):
        if (value := web_shadow.ordering_score(raw)) is not None:
            scores[ranking_id] = value
    existing_scored = len(scores)
    preliminary = sum(
        r.get("Evaluation") == "preliminary" and r["Job Scout ID"] not in changed
        for r in previous
    )
    unavailable = len(previous) - len(changed) - len(eligible) - preliminary
    failures = sum(inference_failure(raw) for raw in shadows)
    additions: Counter[str] = Counter()
    with (
        closing(
            sqlite3.connect(leads.resolve().as_uri() + "?mode=rw", uri=True, timeout=5)
        ) as db,
        db,
    ):
        db.execute("BEGIN IMMEDIATE")
        history = protections(db, Submissions.load(applications))
        key = lead_index(db, known)

        def active_roles() -> dict[object, tuple[str, str]]:
            return {
                role(r["Employer"], r["Job title"]) or r["Job Scout ID"]: (
                    g.lower(),
                    r["Job Scout ID"],
                )
                for g, r in selection(db, history)
                if g in ("Priority", "Review")
            }

        before = active_roles()
        reserved = retry.existing_roles(db) if replay else set()
        restored: set[str] = set()
        inserted: set[str] = set()
        from_mail: dict[str, str] = {}
        mail = {}
        if alerts:
            for ref, cards in alerts.links.items():
                if ref in alerts.conflicts:
                    continue
                mail[ref] = cards
                for card in cards:
                    mail[storage.canonical(card.url)] = cards
        recovery.reconcile(db, historical, web, mail)
        if alerts:
            recovery.repair(db, alerts, history, settings, indeed_only=True)
        archives = web_archives.Archives(db, tokens, evidence)
        known.update(archives.index)
        for (row, retrieved_at), shadow in zip(
            candidates, shadows[: len(candidates)], strict=True
        ):
            keys = posting_keys(row.job)
            plan = plans.get(enrichment.identity(row.job))
            token = enrichment.identity(row.job)
            reopening = (
                archives.match(row.job, complete, history)
                if token in reconsidered
                else None
            )
            if token in reconsidered and (
                not reopening
                or reopening["Job Scout ID"] != reconsidered[token]
                or reopening["Job Scout ID"] in restored
            ):
                skipped += 1
                continue
            match = None if reopening else matches.get(token)
            retry_known = (
                token in retry_tokens
                and role(row.job.company, row.job.title) not in reserved
                and not keys.intersection(archives.index)
            )
            if match and (
                history.matches(
                    match.original["Employer"],
                    match.original["Job title"],
                    {match.original["Posting key"]},
                )
                or role(row.job.company, row.job.title) in before
                or match.original["Posting key"] in archives.index
                or keys.intersection(archives.index)
            ):
                skipped += 1
                continue
            if (
                keys & known and not plan and not reopening and not retry_known
            ) or history.matches(row.job.company, row.job.title, keys):
                skipped += 1
                continue
            if plan:
                identity = int(plan.original["Job Scout ID"])
                raw, link = db.execute(
                    "SELECT fields,application_ref FROM leads WHERE job_id=?",
                    (identity,),
                ).fetchone()
                old = json.loads(raw)
                if (
                    link
                    or any(
                        old.get(field) != plan.original.get(field)
                        for field in (
                            "Employer",
                            "Job title",
                            "Location",
                            "Application URL",
                            "Evaluation",
                            "Enrichment confidence",
                        )
                    )
                    or old.get("Alert hold")
                    or history.matches(
                        old["Employer"], old["Job title"], recovery.identities(old)
                    )
                    or (
                        lead_group(old) not in ("Priority", "Review")
                        and not (
                            replay and retry.hidden(old) and retry.hidden(plan.original)
                        )
                    )
                ):
                    continue
            elif reopening:
                identity = int(reopening["Job Scout ID"])
            else:
                key -= 1
                identity = key
            lead = new_lead(
                row,
                identity,
                signature
                if plan and row.queue not in ("priority", "review")
                else settings.signature,
                retrieved_at,
            )
            ref = alerts.match(row.job) if alerts else ""
            recovery.sources(
                lead,
                website=bool(keys & web),
                cards=alerts.links[ref] if alerts and ref else None,
            )
            lead["Eligibility"] = row.priority.authorization.status.value
            if alerts and ref:
                alerts.outcomes[ref] = f"lead {identity}"
                if row.queue in ("priority", "review"):
                    alerts.full_recommendations.add(ref)
                if not plan:
                    from_mail[str(identity)] = ref
            lead["Neural shadow"] = shadow
            if plan:
                enrichment.apply(old, lead, plan, row)
                recovery.sources(
                    old,
                    website=bool(keys & web),
                    cards=alerts.links[ref] if alerts and ref else None,
                )
                if (
                    replay
                    and retry.hidden(plan.original)
                    and not old.get("Enrichment excluded")
                ):
                    inserted.add(str(identity))
                    additions["returned"] += 1
                lead = old
                additions[
                    "enriched"
                    if plan.original.get("Evaluation") == "preliminary"
                    else "reassessed"
                ] += 1
            elif match:
                original = match.original
                full = lead.copy()
                lead["Gmail alerts"] = original["Gmail alerts"]
                if alerts and ref:
                    recovery.sources(lead, cards=alerts.links[ref])
                discovery_url = original["Application URL"]
                lead["Application URL"] = discovery_url
                lead["Source keys"] = json.dumps(
                    sorted(
                        keys
                        | {original["Posting key"], storage.canonical(discovery_url)}
                    )
                )
                enrichment.apply(lead, full, match, row)
                recovery.sources(lead, website=bool(keys & web))
                if alerts and original["Posting key"] in alerts.links:
                    origin = original["Posting key"]
                    alerts.outcomes[origin] = f"lead {identity}"
                    alerts.full_recommendations.add(origin)
                    alerts.enriched.add(origin)
                    from_mail.setdefault(str(identity), origin)
                additions["returned"] += 1
            elif retry_known:
                additions["returned"] += 1
            elif reopening:
                lead = web_archives.reopen(reopening, lead)
                recovery.sources(
                    lead,
                    website=bool(keys & web),
                    cards=alerts.links[ref] if alerts and ref else None,
                )
                restored.add(str(identity))
            if (value := web_shadow.ordering_score(shadow)) is not None:
                scores[ranking_key(lead)] = value
                additions["updated_scored" if plan or reopening else "neural"] += 1
            else:
                additions[
                    "updated_fallbacks" if plan or reopening else "fallbacks"
                ] += 1
            if plan or reopening:
                db.execute(
                    "UPDATE leads SET fields=? WHERE job_id=?",
                    (json.dumps(lead, sort_keys=True), identity),
                )
            else:
                inserted.add(str(identity))
                db.execute(
                    "INSERT INTO leads(job_id,fields) VALUES (?,?)",
                    (identity, json.dumps(lead, sort_keys=True)),
                )

            if replay:
                reserved.add(role(row.job.company, row.job.title))
            known.update(keys)
            if match:
                known.update(recovery.identities(lead))
        if alerts and (alerts.messages or alerts.recovered):
            for ref, cards in alerts.links.items():
                if ref in alerts.outcomes:
                    continue
                card = combine(cards)
                if not valid_title(card.title):
                    alerts.unusable += 1
                    continue
                card_keys = {ref, storage.canonical(card.url)}
                if card_keys & known or history.matches(
                    card.employer, card.title, card_keys
                ):
                    alerts.outcomes[ref] = (
                        "application duplicate"
                        if history.matches(card.employer, card.title, card_keys)
                        else "known"
                    )
                    continue
                alerts.screened.add(ref)
                alerts.preliminary += 1
                group = recovery.preliminary(card, settings)
                if not group:
                    alerts.outcomes[ref] = "excluded by preliminary screening"
                    continue
                key -= 1
                lead = recovery.partial_lead(card, key, group)
                recovery.sources(lead, cards=cards)
                db.execute(
                    "INSERT INTO leads(job_id,fields) VALUES (?,?)",
                    (key, json.dumps(lead, sort_keys=True)),
                )
                known.update(recovery.identities(lead))
                alerts.outcomes[ref] = f"preliminary {key}"
                inserted.add(str(key))
                from_mail[str(key)] = ref
            db.execute("SAVEPOINT alerts")
            try:
                recovery.repair(db, alerts, history, settings)
                alerts.store(db)
            except (sqlite3.Error, ValueError, TypeError, AttributeError):
                db.execute("ROLLBACK TO alerts")
                errors.append("Gmail registry unavailable. Messages will be retried.")
                alerts.errors += 1
            db.execute("RELEASE alerts")
        if replay:
            replay.save(db)
        # Multiple source observations may represent just one new recommendation.
        for pair, (bucket, identifier) in active_roles().items():
            if pair in before or identifier not in inserted:
                continue
            additions[bucket] += 1
            if alerts and identifier in from_mail:
                alerts.added[from_mail[identifier]] = bucket
                if bucket == "priority":
                    alerts.priority += 1
                else:
                    alerts.review += 1
        if alerts:
            db.execute("SAVEPOINT coverage")
            try:
                alerts.record_coverage(db)
            except sqlite3.Error:
                db.execute("ROLLBACK TO coverage")
                errors.append("Gmail coverage unavailable.")
            db.execute("RELEASE coverage")
        # Rebuild only the derived display order, never the lead records.
        db.execute(
            "CREATE TABLE IF NOT EXISTS web_order(identity TEXT PRIMARY KEY,hybrid REAL NOT NULL)"
        )
        cached = dict(db.execute("SELECT identity,hybrid FROM web_order"))
        if cached != scores:
            db.execute("DELETE FROM web_order")
            db.executemany("INSERT INTO web_order VALUES (?,?)", scores.items())
    return {
        **(
            {
                "held_matches": len(matches),
                "returned": additions["returned"],
                "waiting": len(waiting),
            }
            if replay
            else {}
        ),
        **(alerts.summary() if alerts else {}),
        "examined": examined,
        "neural": additions["neural"],
        "fallbacks": additions["fallbacks"],
        "existing_scored": existing_scored,
        "existing_fallbacks": len(eligible) - existing_scored,
        "preliminary_skipped": preliminary,
        "inputs_unavailable": unavailable,
        "inference_failures": failures,
        "reconsidered": len(set(reconsidered.values())),
        "reopened": len(restored),
        "enriched": additions["enriched"],
        "reassessed": additions["reassessed"],
        "updated_scored": additions["updated_scored"],
        "updated_fallbacks": additions["updated_fallbacks"],
        "priority": additions["priority"],
        "review": additions["review"],
        "known": skipped,
        "errors": errors,
    }


if __name__ == "__main__":
    private = Path("private")
    config = load_companies(private / "config.toml")
    profile = daily.load_settings(
        argparse.Namespace(
            profile=private / "profile.toml",
            search=private / "search.toml",
            priority=private / "priority.toml",
        )
    )
    print(json.dumps(discover(storage.DATABASE, DATABASE, LEADS, config, profile)))
