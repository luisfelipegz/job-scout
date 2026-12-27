"""Reconcile by immutable local IDs. Never write an existing application."""

import hashlib
import json
import re
import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

from job_scout import daily, freshness, lifecycle, registry, storage
from job_scout.models import JobPosting
from job_scout.sheets.feedback import classify
from job_scout.sheets.google import Data
from job_scout.sheets.workbook import (
    ACTIVITY,
    EPOCH,
    LEADS,
    STAGES,
    STATUS,
    Book,
    create,
    write,
)


def digest(value: Any) -> str:
    if isinstance(value, list):
        value = [
            int(v) if isinstance(v, float) and v.is_integer() else v for v in value
        ]
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


def identity(company: str, title: str) -> str:
    def norm(v: str) -> str:
        return re.sub(r"[^a-z0-9]", "", v.casefold())

    return norm(company) + "|" + norm(title)


def urlkey(url: str) -> str:
    return storage.canonical(url) if url.startswith(("http://", "https://")) else ""


def urls(cell: str) -> set[str]:
    """A tracker cell can contain both an aggregator and a direct ATS URL."""
    return {urlkey(x) for x in re.findall(r"https?://[^\s<>\"]+", cell)}


@dataclass(frozen=True)
class Action:
    job: int
    row: int | None = None
    submitted: str = ""
    cv: str = ""
    track: str = ""


@dataclass
class Plan:
    state: Data
    total: int
    requests: list[Data] = field(default_factory=list)
    changes: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    conflicts: list[str] = field(default_factory=list)
    local: list[list[Any]] = field(default_factory=list)
    added: int = 0

    def signature(self) -> str:
        return digest(
            [self.total, self.requests, self.local, self.state, self.warnings]
        )


def application(
    plan: Plan,
    book: Book,
    action: Action,
    job: JobPosting,
    matches: set[int],
    today: date,
) -> tuple[int, list[Any]]:
    if action.row is not None:
        values = book.records.get(action.row)
        if values is None or action.row not in matches:
            raise ValueError("Link requires matching URL or company and title.")
        if values[9] not in book.cvs or values[11] not in STAGES:
            raise ValueError("Check CV ID and stage on the manual application.")
        plan.changes.append(
            f"Link #{action.job} to Applications row {action.row} locally"
        )
        return action.row, values
    if matches:
        raise ValueError(
            f"Possible existing application rows {sorted(matches)}. Use --link after review."
        )
    day = date.fromisoformat(action.submitted)
    if day > today or day <= EPOCH:
        raise ValueError("Invalid submission date.")
    row = book.last + 1
    book.validate(row, action.cv, action.track)
    values = [
        (day - EPOCH).days,
        job.company,
        job.title,
        action.track,
        job.location or "",
        "",
        "",
        job.url,
        "",
        action.cv,
        "",
        "Applied",
        "",
        "",
        "",
    ]
    for col, end in [(0, 5), (7, 8), (9, 10), (11, 12)]:
        plan.requests.append(write(book.apps.id, row, col, values[col:end]))
    plan.changes.append(
        f"Applications A{row}:E{row}, H{row}, J{row}, L{row} for #{action.job}. Preserve N{row}."
    )
    plan.added = 1
    return row, values


def build(
    db: sqlite3.Connection,
    book: Book,
    state: Data,
    stamp: str,
    action: Action | None = None,
    *,
    shortlist: set[int] | None = None,
) -> Plan:
    now = datetime.fromisoformat(stamp)
    plan = Plan(
        {"leads": {}, "links": {}, "events": dict(state.get("events", {}))}, book.total
    )
    target = book.tabs.get(LEADS)
    if state.get("rolling"):
        plan.state["rolling"] = state["rolling"]
        if shortlist is None:
            shortlist = set()  # Never admit the full portfolio into a curated workbook.
    if target and target.val(1, 17) == "Daily rank" and shortlist is None:
        raise ValueError("Reconcile the rolling queue before syncing.")
    notes: dict[str, str] = {}
    manual_status = dict(state.get("manual_status", {}))
    plan.state.update(notes=notes, manual_status=manual_status)
    if state.get("notes") and target and not target.val(1, 16):
        raise ValueError("Missing feedback column. Restore Q before syncing.")
    if target and not state:
        raise ValueError(
            "Leads tab exists without a local binding. Restore the matching database before sync."
        )
    if state and (not target or target.id != state["sheet"]):
        raise ValueError("Linked leads tab missing or replaced.")
    sheet = target.id if target else max(t.id for t in book.tabs.values()) + 1
    plan.state["sheet"] = sheet
    rows: dict[int, tuple[int, list[Any]]] = {}
    last = 1
    if target:
        for i in range(2, target.size + 1):
            line = target.row(i, 17)
            if all(x == "" for x in line):
                continue
            if not str(line[0]).isdigit() or int(line[0]) in rows:
                raise ValueError(f"Invalid or duplicate lead ID at row {i}.")
            if not isinstance(line[16], str) or "formulaValue" in target.cell(
                i, 16
            ).get("userEnteredValue", {}):
                raise ValueError(f"Use plain text for feedback at Q{i}.")
            if line[16]:
                notes[str(line[0])] = digest(line[16])
            rows[int(line[0])] = (i, line)
            last = i
    if set(map(str, rows)) != set(state.get("leads", {})):
        raise ValueError(
            "Lead IDs changed outside sync. Restore or reconcile the affected rows."
        )
    by_url: dict[str, set[int]] = defaultdict(set)
    by_name: dict[str, set[int]] = defaultdict(set)
    for n, record in book.records.items():
        for key in urls(str(record[7])):
            by_url[key].add(n)
        by_name[identity(record[1], record[2])].add(n)
    for label, index in [("URL", by_url), ("company/title", by_name)]:
        for numbers in index.values():
            if len(numbers) > 1:
                plan.warnings.append(
                    f"Applications rows {sorted(numbers)} share {label}."
                )
    jobs = {
        r["id"]: r
        for r in db.execute("""SELECT j.*,p.original,p.confidence,p.provenance,p.last_published FROM jobs j
        JOIN publication p ON j.id=p.job JOIN sources s USING(source,board)
        WHERE s.status='active' AND s.access='public'""")
    }
    if action and action.job not in jobs:
        raise ValueError("Unknown local posting.")
    if not rows.keys() <= jobs.keys():
        raise ValueError("Missing local lead identity.")
    groups, _ = registry.link(db, persist=False)
    used = {groups[k] for k in rows}
    matches_by_group: dict[int, set[int]] = defaultdict(set)
    for k, r in jobs.items():
        if r["canonical"] in by_url:
            matches_by_group[groups[k]].update(by_url[r["canonical"]])
    blocked = {
        groups[k]
        for k, r in jobs.items()
        if r["application"] != "none" or r["feedback"] in lifecycle.PAUSED
    }
    policy = freshness.load()
    ranked = daily.listings(
        db,
        {
            k: "cached"
            for k, r in jobs.items()
            if r["queue"] != "audit"
            and not r["misses"]
            and (shortlist is None or k in shortlist)
        },
        policy,
        now,
    )
    order = list(
        dict.fromkeys(
            [x.key for x in ranked] + list(rows) + ([action.job] if action else [])
        )
    )
    linked: set[int] = set()
    if action and groups[action.job] in {
        groups[int(sid)] for sid in state.get("links", {})
    }:
        raise ValueError("Lead or duplicate already linked.")
    activity = book.tabs[ACTIVITY]
    tags: dict[int, list[str]] = defaultdict(list)
    for tag in db.execute("SELECT job,category FROM discovery ORDER BY category"):
        tags[tag[0]].append(tag[1])
    for k in order:
        row = jobs[k]
        job = storage.restore(row["posting"])
        sid = str(k)
        previous = state.get("leads", {}).get(sid)
        oldlink = state.get("links", {}).get(sid)
        explicit = action if action and action.job == k else None
        if (
            not previous
            and not explicit
            and (groups[k] in used or groups[k] in blocked)
        ):
            continue
        matches = matches_by_group.get(groups[k], set()) | by_name.get(
            identity(job.company, job.title), set()
        )
        if explicit and (oldlink or (groups[k] in used and not previous)):
            raise ValueError("This lead or a duplicate is already linked.")
        stage = row["application"]
        feedback = row["feedback"]
        status = (
            "Applied"
            if stage != "none"
            else "Dismissed"
            if feedback in lifecycle.REJECTED
            else "Revisit"
            if feedback == "skipped"
            else next(a for a, b in STATUS.items() if b == feedback)
        )
        if previous:
            dest, remote = rows[k]
            if digest(remote[:14]) != previous["hash"]:
                plan.conflicts.append(f"Leads A{dest}:N{dest} edited manually.")
            manual = remote[14]
            if remote[15] != previous["synced"]:
                plan.conflicts.append(f"Leads P{dest} was edited manually.")
            note = (
                remote[16] if notes.get(sid) != state.get("notes", {}).get(sid) else ""
            )
            if not note.strip():
                note = ""
            changed_status = manual != previous["status"]
            if changed_status:
                manual_status[sid] = manual
            if manual == "Applied" and not explicit and not oldlink:
                if stage == "none":
                    plan.local.append([k, None, "applied", None])
                    plan.warnings.append(
                        f"#{k} marked Applied locally. Confirm tracker details separately."
                    )
                status = "Applied"
            elif changed_status and not (manual == "Applied" and explicit):
                if (
                    manual not in STATUS
                    or feedback in ("skipped", "not_qualified", "not_interested")
                    or stage != "none"
                    or explicit
                    or oldlink
                    or (previous["status"] != status and manual != status)
                ):
                    plan.conflicts.append(
                        f"Leads O{dest} needs explicit reconciliation."
                    )
                else:
                    feedback = STATUS[manual]
                    status = manual
                    if row["feedback"] != feedback and not (
                        note and manual == "Dismissed"
                    ):
                        plan.local.append([k, feedback, None, None])
            elif sid in manual_status and manual != status and not explicit:
                plan.conflicts.append(f"Leads O{dest} conflicts with local history.")
            if note:
                if manual == "Dismissed" and feedback == "dismissed":
                    plan.local.append([k, feedback, None, note, classify(note)])
                else:
                    plan.local.append([k, None, None, note, classify(note)])
        else:
            remote = []
            dest = last + 1
        if explicit or oldlink:
            if explicit:
                n, rec = application(
                    plan,
                    book,
                    explicit,
                    job,
                    matches,
                    now.astimezone(ZoneInfo(book.timezone)).date(),
                )
            else:
                found = [
                    (i, r)
                    for i, r in book.records.items()
                    if digest([r[0], r[1], r[2], r[7], r[9]]) == oldlink["identity"]
                ]
                if len(found) != 1:
                    plan.conflicts.append(
                        f"Application for #{k} moved ambiguously or changed identity."
                    )
                    continue
                n, rec = found[0]
            if (
                n in linked
                or rec[11] not in STAGES
                or rec[11] not in book.apps.choices(n, 11)
            ):
                plan.conflicts.append(
                    f"Applications row {n} linked twice or invalid stage."
                )
                continue
            linked.add(n)
            new_stage = STAGES[rec[11]]
            if stage != new_stage:
                if stage != (oldlink["stage"] if oldlink else "none") and not (
                    explicit and stage == "applied"
                ):
                    plan.conflicts.append(
                        f"Conflicting local stage for #{k} and Applications L{n}."
                    )
                else:
                    plan.local.append([k, None, new_stage, None])
            status = "Applied"
            plan.state["links"][sid] = {
                "identity": digest([rec[0], rec[1], rec[2], rec[7], rec[9]]),
                "row": n,
                "date": rec[0],
                "cv": rec[9],
                "stage": new_stage,
            }
            for i in range(5, activity.size + 1):
                event = activity.row(i, 9)
                if (
                    event[0]
                    and event[3]
                    and identity(event[1], event[2]) == identity(rec[1], rec[2])
                ):
                    if len(by_name[identity(rec[1], rec[2])]) > 1:
                        plan.warnings.append(
                            f"Activity Log row {i} ambiguous. No import."
                        )
                        continue
                    marker = digest([k, event])
                    if marker not in plan.state["events"]:
                        plan.state["events"][marker] = k
                        plan.local.append(
                            [
                                k,
                                None,
                                None,
                                f"Activity Log row {i} | {event[3]} | {event[6]} | {event[7]}",
                            ]
                        )
        elif matches and not previous:
            plan.warnings.append(
                f"Hold #{k} for possible Applications rows {sorted(matches)}."
            )
            continue
        elif stage != "none" and not (previous and remote[14] == "Applied"):
            plan.conflicts.append(f"#{k} needs a confirmed date and CV or --link.")
            continue
        if previous and matches and not (explicit or oldlink):
            plan.warnings.append(
                f"Hold tracker link for #{k} pending review of rows {sorted(matches)}."
            )
        used.add(groups[k])
        info = json.loads(row["assessment"])
        timing = freshness.assess(row, now, policy)
        published = (
            datetime.fromisoformat(row["original"])
            if row["confidence"] == "high"
            else None
        )
        queue = "Inactive" if row["misses"] else row["queue"].title()
        urgent = (
            timing.asap and not row["misses"] and status not in ("Applied", "Dismissed")
        )
        values = [
            k,
            row["first_seen"],
            job.company,
            job.title,
            ", ".join(tags[k])
            or ", ".join(info["decision"]["categories"])
            or "Unclassified",
            job.location or "",
            info["fit"]["score"] if info["fit"]["score"] is not None else "",
            info["priority"]["value"] if info["priority"]["value"] is not None else "",
            queue,
            published.isoformat() if published else "",
            (now - published).days if published else "",
            row["confidence"],
            "Apply ASAP" if urgent else timing.band,
            job.url,
            status,
        ]
        if previous and shortlist is not None:
            # Preserve original scores and previously verified redirects.
            values[6:9] = remote[6:9]
            values[13] = remote[13]
        if not previous:
            last = dest
            plan.requests.append(write(sheet, dest, 0, [*values, stamp]))
            plan.changes.append(f"{LEADS} A{dest}:P{dest} add #{k}")
        elif values != remote[:15] or previous["status"] != status:
            for col, v in enumerate(values):
                if remote[col] != v:
                    plan.requests.append(write(sheet, dest, col, [v]))
                    plan.changes.append(f"{LEADS} {chr(65 + col)}{dest} update #{k}")
            plan.requests.append(write(sheet, dest, 15, [stamp]))
            plan.changes.append(f"{LEADS} P{dest} sync time")
        changed = not previous or values != remote[:15] or previous["status"] != status
        plan.state["leads"][sid] = {
            "hash": digest(values[:14]),
            "status": status,
            "synced": stamp if changed else remote[15],
        }
    if not target:
        plan.requests[:0] = create(sheet, max(1000, last + 100))
        plan.changes.insert(
            0,
            f"Create {LEADS} A1:Q1 with filters, frozen header, ID, status dropdown and ASAP highlighting.",
        )
    elif last > target.size:
        plan.requests.insert(
            0,
            {
                "appendDimension": {
                    "sheetId": sheet,
                    "dimension": "ROWS",
                    "length": last - target.size,
                }
            },
        )
    return plan
