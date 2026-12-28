"""Offline title-screen replay. No network, publication or model calls."""

import csv
import hashlib
import json
import re
import sqlite3
from argparse import Namespace
from collections import Counter, defaultdict
from dataclasses import replace
from pathlib import Path
from typing import Any

import lead_bank as bank
import lead_recovery as lr
import skill_bank
import web_discovery as web
from gmail_alerts import Alert, combine, valid_title
from gmail_discovery import reference
from job_scout.classification import match
from job_scout.daily import Settings, load_settings
from job_scout.discovery import NON_ROLE, broaden
from job_scout.discovery import tags as technical_tags
from job_scout.filtering import evaluate
from job_scout.models import JobPosting
from job_scout.posting_identity import canonical, role
from job_scout.priority import geography, seniority
from job_scout.screening import restrictions

ROOT = Path("private")
OUT = ROOT / "phase4a"
GAP = "no target category matched"
NARROW = {
    "research_engineering": ("applied researcher",),
    "quantitative_research": (
        "quant risk researcher",
        "phd program - quantitative finance",
    ),
}
BROAD = {
    "research_engineering": (
        "research staff",
        "research, audio",
        "research scientist",
        "industrial scientist",
        "physics research",
        "semiconductor research",
        "researcher",
        "associate, research",
    ),
    "machine_learning": ("ai/ml developer",),
    "quantitative_research": (
        "systematic portfolio strategy",
        "data strategist",
        "quant risk analyst",
        "systematic research",
        "quantitative finance",
        "quant/systematic",
        "fundamental research analyst",
    ),
}
Row = dict[str, Any]


def expand(settings: Settings, broad: bool) -> Settings:
    synonyms = dict(settings.search.synonyms)
    for extra in [NARROW, BROAD] if broad else [NARROW]:
        for key, phrases in extra.items():
            synonyms[key] = synonyms.get(key, ()) + phrases
    return replace(settings, search=replace(settings.search, synonyms=synonyms))


def explain(c: Alert, s: Settings) -> Row:
    """Expose intermediate gates even when preliminary would short-circuit."""
    j = JobPosting(
        c.platform,
        "",
        reference(c.url),
        c.employer,
        c.title,
        c.url,
        c.location or None,
        "\n".join(filter(None, (c.seniority, c.snippet))) or None,
    )
    search = s.search
    d = broaden(j, evaluate(j, search, borderline=True, actionable=True))
    if s.access.opt and any(
        x.rule == "sponsorship" and x.status == "INELIGIBLE"
        for x in d.eligibility.checks
    ):
        search = replace(
            search, constraints=replace(search.constraints, needs_sponsorship=False)
        )
        d = broaden(j, evaluate(j, search, borderline=True, actionable=True))
    status, signals = restrictions(j, s.access)
    geo = geography(j, s.policy)
    level = seniority(j, s.profile, s.policy)
    tags = technical_tags(j)
    reasons = [
        name
        for name, hit in [
            ("invalid title", not valid_title(c.title)),
            ("conflict", c.conflict),
            ("non-role", NON_ROLE.search(c.title)),
        ]
        if hit
    ]
    reasons.extend(d.exclusions)
    if status == "ineligible":
        reasons.append("authorization")
    if geo.state == "no":
        reasons.append("geography")
    if level.state == "no":
        reasons.append("seniority")
    if not (d.categories or tags) and GAP not in reasons:
        reasons.append(GAP)
    baseline = lr.preliminary(c, s)
    if bool(baseline) == bool(reasons):
        raise ValueError("Screen and attribution disagree")
    return {
        "categories": d.categories,
        "tags": tags,
        "seniority": level.state + ": " + level.reason,
        "geography": geo.state + ": " + geo.reason,
        "eligibility": (status, signals, str(d.eligibility)),
        "notes": d.notes,
        "phrase": match(c.title, search.exclude_titles),
        "reasons": tuple(reasons),
        "first": next(iter(reasons), ""),
        "independent": tuple(reasons[1:]),
        "A": baseline or "Excluded",
    }


def judgment(title: str, reasons: tuple[str, ...]) -> str:
    """Qualitative triage only. No independent relevance labels on these cards."""
    if (
        "geography" in reasons
        or "non-role" in reasons
        or match(title, ("intern", "director", "manager"))
        and "excluded title phrase matched" in reasons
    ):
        return "confirmed policy exclusion"
    if re.search(
        r"applied researcher|quant risk researcher|quantitative finance|ai/ml developer|systematic portfolio strategy",
        title,
        re.IGNORECASE,
    ):
        return "strong for investigation"
    if re.search(
        r"research|strategist|quant|data engineer|automation engineer|analytics expert|floor trader|engineering graduate|data strategy",
        title,
        re.IGNORECASE,
    ) and not re.search(
        "clinical|research finance|principal|lead|product experience|deployment|insights strategist",
        title,
        re.IGNORECASE,
    ):
        return "insufficient evidence"
    return "likely exclusion"


def replay(c: Alert, variants: list[Settings]) -> Row:
    row = explain(c, variants[0])
    group = judgment(c.title, row["reasons"])
    row["assessment"] = group if row["reasons"] else "retained"
    for key, s in zip("BC", variants[1:], strict=True):
        row[key] = (
            row["A"] if row["reasons"] != (GAP,) else lr.preliminary(c, s) or "Excluded"
        )
    extra = match(
        c.title,
        (
            "data strategy & sourcing",
            "floor trader",
            "quantitive analyst",
            "data engineer",
        ),
    )
    if (
        row["reasons"] == (GAP,)
        and (row["C"] != row["A"] or extra)
        and not match(c.title, ("principal", "lead", "product experience"))
    ):
        row["D"] = "Evidence required"
    else:
        row["D"] = row["A"]
    return row


def write(name: str, rows: list[Row]) -> None:
    with (OUT / name).open("w", newline="", encoding="utf8") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def readonly(path: Path) -> sqlite3.Connection:
    if Path(str(path) + "-wal").exists():
        raise ValueError("Use a consistent offline snapshot")
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)


def sample(rows: list[Row]) -> list[Row]:
    """Purposeful contrasts, one per family. Shuffle independently of outcome."""
    chosen = []
    for phrase in (
        "applied researcher",
        "research staff",
        "audio expertise",
        "quantitative finance",
        "systematic portfolio",
        "data strategist",
        "quant risk researcher",
        "fundamental research",
        "ai/ml developer",
        "principal researcher",
        "data engineer",
        "quantitative research intern",
        "quantitative researcher",
        "sales analyst",
        "financial advisor",
        "floor trader",
        "product experience",
        "data strategy & sourcing",
    ):
        for row in rows:
            if match(row["title"], (phrase,)) and row not in chosen:
                chosen.append(row)
                break
    return [
        {
            k: r[k]
            for k in (
                "employer",
                "title",
                "location",
                "employment",
                "compensation",
                "snippet",
            )
        }
        for r in sorted(
            chosen, key=lambda x: hashlib.sha256(x["identity"].encode()).digest()
        )
    ]


def main() -> None:
    s = load_settings(
        Namespace(
            **{k: ROOT / (k + ".toml") for k in ("profile", "search", "priority")}
        )
    )
    variants = [s, expand(s, False), expand(s, True)]
    db = readonly(ROOT / "web/leads.sqlite3")
    legacy = readonly(ROOT / "job-scout.sqlite3")
    history = bank.Submissions.load(ROOT / "web/applications.sqlite3")
    protected = bank.protections(db, history)
    active = {
        role(r["Employer"], r["Job title"])
        for g, r in bank.selection(db, history)
        if g in ("Priority", "Review")
    }
    known = web.legacy_index(legacy)
    web.lead_index(db, known)
    bodies: Counter[tuple[str, str] | None] = Counter()
    jobs = {}
    for ident, raw in legacy.execute("select id,posting from jobs"):
        job = json.loads(raw)
        jobs[ident] = job
        if job.get("description"):
            bodies[role(job["company"], job["title"])] += 1
    rows = []
    seen: dict[str, set[tuple[str, str]]] = defaultdict(set)
    pool = set()
    for key, raw, outcome in db.execute(
        "select * from gmail_postings order by posting_key"
    ):
        if outcome != "excluded by preliminary screening":
            continue
        cards = []
        for v in json.loads(raw).values():
            v.pop("history", None)
            if v.get("invalid_reason") != "section heading":
                cards.append(Alert(**v))
        c = combine(cards)
        pair = role(c.employer, c.title)
        if not pair:
            raise ValueError("Missing role")
        pool.add(pair)
        keys = {key, canonical(c.url)}
        guard = (
            "application"
            if history.matches(c.employer, c.title, keys)
            else "protected archive"
            if protected.matches(c.employer, c.title, keys)
            else "known URL"
            if keys & known
            else "active role"
            if pair in active
            else ""
        )
        row = dict(
            identity=key,
            employer=c.employer,
            title=c.title,
            location=c.location,
            provider=c.platform,
            employment=c.employment_type,
            compensation=c.salary,
            snippet=c.snippet,
            normalized=pair[1],
            possible_local_descriptions=bodies[pair],
            guard=guard,
            **replay(c, variants),
        )
        if row["A"] != "Excluded":
            raise ValueError("Stored outcome drift")
        for k in "BCD":
            if row[k] != "Excluded":
                row[k] = guard or ("duplicate role" if pair in seen[k] else row[k])
                seen[k].add(pair)
        rows.append(row)
    controls = []
    for line in (
        (ROOT / "training/technical-1/251973ee43646571/examples.jsonl")
        .read_text()
        .splitlines()
    ):
        item = json.loads(line)
        job = jobs[item["job"]]
        if role(item["employer"], item["title"]) != role(job["company"], job["title"]):
            raise ValueError("Control identity drift")
        c = Alert(
            "",
            "",
            "local",
            job["url"],
            item["title"],
            item["employer"],
            job.get("location") or "",
        )
        controls.append(
            dict(
                job=item["job"],
                grade=item["rating"],
                overlap=role(c.employer, c.title) in pool,
                group=item["group"],
                **replay(c, variants),
            )
        )
    skills = skill_bank.load_skills()
    OUT.mkdir(mode=0o700, exist_ok=True)
    write("exclusions.csv", rows)
    write("controls.csv", controls)
    write("sample.csv", sample(rows))
    print(len(skills), "skills", sum(bool(x.evidence) for x in skills), "with evidence")
    print(len(pool), Counter(r["reasons"] for r in rows))
    for k in "ABCD":
        print(
            k,
            Counter(r[k] for r in rows),
            Counter((r["grade"], r[k]) for r in controls),
        )


if __name__ == "__main__":
    main()
