"""Experimental assessment of stored evidence. No production scores are computed."""

import argparse
import json
import re
import sqlite3
import sys
from collections.abc import Iterator, Sequence
from dataclasses import asdict, dataclass
from typing import Any

from . import storage
from .skills import cleanup, inventory, taxonomy
from .skills.extract import VERSION, Evidence, key, mentions
from .skills.market import quality


@dataclass(frozen=True)
class Rating:
    practical: str = "unknown"
    theoretical: str = "unknown"


@dataclass(frozen=True)
class Requirement:
    job_id: int
    evidence: Evidence
    skill: str | None
    mapping: str
    importance: str
    dimension: str | None
    threshold: str | None
    confirmed: str | None
    status: str
    reason: str


@dataclass(frozen=True)
class Constraint:
    rule: str
    status: str
    evidence: str


@dataclass(frozen=True)
class Analysis:
    job_id: int
    employer: str
    title: str
    description_quality: str
    requirements: list[Requirement]
    constraints: list[Constraint]
    assessed: int
    total: int
    findings: list[str]


def ratings(db: sqlite3.Connection) -> dict[str, Rating]:
    blocked = cleanup.archived(db) | {
        r[0] for r in db.execute("SELECT skill FROM skill_overlay WHERE ambiguous=1")
    }
    return {
        r["id"]: Rating(
            r["current_level"] if r["confirmed"] and r["current_level"] else "unknown",
            r["theory"] if r["theory_confirmed"] and r["theory"] else "unknown",
        )
        for r in db.execute("SELECT * FROM skill_inventory")
        if r["id"] not in blocked
    }


# Restrict modifiers to the immediate noun phrase. "Strong" and years are
# intentionally outside the proficiency scale.
LEVEL = r"basic|working|advanced|expert"
MODE = r"theoretical (?:knowledge|understanding)|theory|hands[- ]on(?: experience)?|practical(?: experience| proficiency| skills)?|programming experience|experience|proficiency|knowledge|understanding"
LEFT = re.compile(
    rf"\b(?:(?P<level>{LEVEL})(?:[- ]level)?\s+)?(?:(?P<mode>{MODE})\s+(?:(?:of|in|with|using)\s+)?)?$",
    re.IGNORECASE,
)
RIGHT = re.compile(
    rf"^\s*(?:[(:-]\s*)?(?:(?P<level>{LEVEL})(?:[- ]level)?\b\s*)?(?P<mode>{MODE})?\b",
    re.IGNORECASE,
)


def modifiers(part: str, start: int, term: str) -> tuple[str | None, str | None]:
    before = LEFT.search(part[:start])
    after = RIGHT.match(part[start + len(term) :])
    # A following flattened bullet can start with "Experience developing ...".
    if before and before["mode"]:
        after = None
    prefix = part[:start]
    levels: set[str] = set()
    if re.search(r"\bexpert (?:in|with) $", prefix, re.IGNORECASE):
        levels.add("expert")
    dimensions: set[str] = set()
    if re.search(
        r"\b(?:ability to (?:use|program in)|hands[- ]on (?:work|expertise) (?:with|in)) $",
        prefix,
        re.IGNORECASE,
    ):
        dimensions.add("practical")
    for m in (before, after):
        if not m:
            continue
        if m["level"]:
            levels.add(m["level"].lower())
        mode = (m["mode"] or "").lower()
        if mode.startswith(("theoretical", "theory")):
            dimensions.add("theoretical")
        elif mode.startswith(("hands", "practical", "experience", "programming")):
            dimensions.add("practical")
    return (
        next(iter(dimensions)) if len(dimensions) == 1 else None,
        next(iter(levels)) if len(levels) == 1 else None,
    )


AMBIGUOUS = re.compile(
    r"\btransformers\b|" + cleanup.COMPOSITE_PATTERN.pattern, re.IGNORECASE
)
ML = re.compile(
    r"\b(?:neural|deep learning|attention mechanisms?|self[- ]supervised|language models?|nlp|llms?|autoregressive sequence models|autoregressive VLA transformers|mixture of experts \(moe\) transformers|vision transformers|transformers for (?:text|vision)|machine learning)\b",
    re.IGNORECASE,
)


def observations(body: str) -> Iterator[tuple[str | None, Evidence, str, str, int]]:
    spans = tuple(m.span() for m in cleanup.COMPOSITE_PATTERN.finditer(body))
    for source, items in (
        (VERSION, mentions(body)),
        (
            taxonomy.VERSION,
            mentions(body, matcher=taxonomy.EXTRA, lookup=taxonomy.ALIASES),
        ),
        (
            "direct phrase",
            mentions(
                body,
                matcher=cleanup.DIRECT,
                lookup={cleanup.FEATURE: cleanup.FEATURE, cleanup.CLOUD: cleanup.CLOUD},
                excluded=spans,
            ),
        ),
    ):
        for skill, e, part, start in items:
            if e.kind != "context":
                yield skill, e, source, part, start
    lookup = {key(m[0]): key(m[0]) for m in AMBIGUOUS.finditer(body)}
    if lookup:
        for name, e, part, start in mentions(body, matcher=AMBIGUOUS, lookup=lookup):
            if e.kind == "context":
                continue
            local = part[max(0, start - 65) : start + 75]
            if (
                name == "transformers"
                and ML.search(local)
                and not re.search(
                    r"voltage|electrical|power transformers|hugging ?face|substation",
                    local,
                    re.IGNORECASE,
                )
            ):
                yield cleanup.MODELS, e, "ML context (medium confidence)", part, start
            else:
                yield None, e, "ambiguous term", part, start


def compare_level(value: str, level: str | None) -> tuple[str, str]:
    if value == "unknown":
        return "unknown", "No confirmed rating for this dimension"
    if not level:
        return "ambiguous", "No explicit proficiency threshold"
    if inventory.LEVELS.index(value) < inventory.LEVELS.index(level):
        return "gap", "Confirmed rating below explicit threshold"
    return "satisfied", "Confirmed rating meets explicit threshold"


def requirements(job_id: int, body: str, known: dict[str, Rating]) -> list[Requirement]:
    unique: dict[tuple[str, str | None, str], Requirement] = {}
    observed = list(observations(body))
    for skill, e, source, part, start in observed:
        # Prefer the specific phrase over any shorter match inside that occurrence.
        if any(
            other_part == part
            and pos <= start
            and pos + len(other.term) >= start + len(e.term)
            and len(other.term) > len(e.term)
            for _, other, _, other_part, pos in observed
        ):
            continue
        suffix = part[start + len(e.term) :]
        if skill == "aws" and re.match(
            r"\s+(?:schedules?|shifts?)\b", suffix, re.IGNORECASE
        ):
            continue
        if re.match(
            r"\s*For [^,]+, we must\b", part, re.IGNORECASE
        ) and start < part.index(","):
            continue
        mode, level = modifiers(part, start, e.term)
        importance = "unspecified" if e.kind == "requested" else e.kind
        # Flattened example lists and preference markers can precede an unrelated "must".
        if (
            re.match(
                r"[^()\n.;]{0,40}\) (?:is |are )?(?:highly )?desired\b",
                suffix,
                re.IGNORECASE,
            )
            and "(" in part[:start]
        ):
            importance = "preferred"
            source += " / desired list"
        elif (
            importance == "required"
            and ")" in suffix
            and re.search(
                r"\(e\.g\.,? [^()]{0,100}" + re.escape(e.term) + r"(?!\w)",
                e.excerpt,
                re.IGNORECASE,
            )
        ):
            importance = "unspecified"
            source += " / example only"
        value = None
        if skill is None or skill in taxonomy.UNCLEAR:
            skill = None
            status, reason = "unresolved", "No safe canonical mapping"
        elif mode is None:
            status, reason = (
                "ambiguous",
                "Practical versus theoretical dimension unclear",
            )
        else:
            rating = known.get(skill, Rating())
            value = rating.practical if mode == "practical" else rating.theoretical
            status, reason = compare_level(value, level)
        item = Requirement(
            job_id, e, skill, source, importance, mode, level, value, status, reason
        )
        identity = (skill or key(e.term), mode, importance)
        prior = unique.get(identity)
        if not prior or inventory.LEVELS.index(
            level or "unknown"
        ) > inventory.LEVELS.index(prior.threshold or "unknown"):
            unique[identity] = item
    # An unqualified repeat adds no new dimension to an explicit requirement.
    for (name, dimension, importance), item in list(unique.items()):
        if (
            dimension is None
            and item.threshold is None
            and any(
                (name, d, importance) in unique for d in ("practical", "theoretical")
            )
        ):
            del unique[name, dimension, importance]
    return list(unique.values())


# These clauses are review evidence only. No inference of missing experience
# or credentials from an incomplete candidate profile.
RULES = {
    "professional experience": r"\b\d+\+?\s*(?:years?|yrs?)\b.{0,65}(?:experience|professional|industry|post[- ]degree|post[- ]phd)",
    "leadership": r"people management|manag(?:e|ing|ed) (?:a )?teams?|leadership experience|direct reports",
    "credential": r"\b(?:ph\.?d|doctorate|degree|bachelor|master|certification|license)\b",
    "domain experience": r"(?:industry|commercial|trading|production|clinical|professional) experience|track record (?:of|in)",
    "authorization": r"citizenship|security clearance|work authorization|authorized to work|export control|sponsorship",
    "other eligibility": r"currently enrolled|current student|must reside|must be based|must be located",
}


def constraints(body: str, assessment: dict[str, Any]) -> list[Constraint]:
    priority = assessment.get("priority", {})
    decision = assessment.get("decision", {}).get("eligibility", {})
    checks = list(priority.get("authorization", decision).get("checks", []))
    # The final authorization assessment can supersede earlier sponsorship checks.
    checks.extend(
        c
        for c in decision.get("checks", [])
        if c["rule"] == "experience" and c not in checks
    )
    result = []
    for check in checks:
        rule, reason = check["rule"], check["reason"]
        explicit = rule in {
            "sponsorship",
            "work authorization",
            "experience",
            "access evidence",
        } and reason.startswith(
            ("posting:", "posting minimum:", "citizen:", "clearance:", "export:")
        )
        if explicit and check["status"] == "INELIGIBLE":
            result.append(Constraint(rule, "barrier", reason))
        elif check["status"] != "ELIGIBLE":
            result.append(Constraint(rule, "unknown", reason))
    level = priority.get("level", {})
    if level.get("state") == "no":
        result.append(Constraint("career stage", "review", level["reason"]))
    for clause in re.split(r"[;!?•\n]|\.(?=\s|$)", body):
        for name, pattern in RULES.items():
            match = re.search(pattern, clause, re.IGNORECASE)
            if match:
                excerpt = clause[max(0, match.start() - 65) : match.end() + 65].strip()
                if re.search(
                    r"preferred|optional|nice to have|a plus|without regard|veteran status|genetic information|equal opportunity|we have a .{0,25}track record|our track record",
                    excerpt,
                    re.IGNORECASE,
                ):
                    continue
                result.append(Constraint(name, "review", excerpt))
    return list(dict.fromkeys(result))


def analyze(
    db: sqlite3.Connection, job_id: int, *, known: dict[str, Rating] | None = None
) -> Analysis:
    row = db.execute(
        "SELECT posting,assessment FROM jobs WHERE id=?", (job_id,)
    ).fetchone()
    if not row:
        raise ValueError(f"No stored job #{job_id}")
    meta = db.execute("SELECT version FROM skill_meta").fetchone()
    if not meta or meta[0] != 2:
        raise ValueError("Granular inventory required")
    job = storage.restore(row["posting"])
    body = job.description or ""
    skills = requirements(job_id, body, ratings(db) if known is None else known)
    checks = constraints(body, json.loads(row["assessment"]))
    return summarize(job_id, job.company, job.title, quality(body), skills, checks)


def summarize(
    job_id: int,
    employer: str,
    title: str,
    description_quality: str,
    skills: list[Requirement],
    checks: list[Constraint],
) -> Analysis:
    core = [r for r in skills if r.importance != "preferred"]
    assessed = sum(r.status in ("gap", "satisfied") for r in core)
    findings = []
    if any(r.status == "gap" and r.importance == "required" for r in core):
        findings.append("Skill gaps identified")
    if any(c.status == "barrier" for c in checks):
        findings.append("Non-skill barriers identified")
    if (
        description_quality != "usable"
        or not core
        or assessed < len(core)
        or any(r.importance == "unspecified" for r in core)
        or any(
            c.status == "review"
            or (
                c.status == "unknown"
                and c.rule not in {"sponsorship", "individual authorization"}
            )
            for c in checks
        )
    ):
        findings.append("Insufficient information")
    return Analysis(
        job_id,
        employer,
        title,
        description_quality,
        skills,
        checks,
        assessed,
        len(core),
        findings or ["Accessible on assessed requirements"],
    )


def render(a: Analysis) -> str:
    lines = [
        f"#{a.job_id} {a.employer} — {a.title}",
        " | ".join(a.findings),
        f"Description {a.description_quality} · {a.assessed}/{a.total} required or unspecified skill comparisons assessable. Full eligibility unverified.",
    ]
    if any(r.importance == "unspecified" for r in a.requirements):
        lines.append("Unspecified importance leaves mandatory scope uncertain.")
    if any(c.status == "review" for c in a.constraints):
        lines.append("Review flags require verification before clearance.")
    for r in a.requirements:
        lines.append(
            f"- {r.importance} · {r.skill or r.evidence.term} · {r.dimension or 'dimension unclear'} · threshold {r.threshold or 'unknown'} · confirmed {r.confirmed or 'unknown'} · {r.status} — {r.reason} ({r.mapping}, extraction {r.evidence.confidence})\n  {r.evidence.excerpt}"
        )
    if not a.total:
        lines.append("No required or unspecified skill evidence extracted.")
    for c in a.constraints:
        lines.append(f"- {c.rule} [{c.status}] {c.evidence}")
    return "\n".join(lines)


def main(argv: Sequence[str]) -> int:
    if argv and argv[0] == "opportunities":
        from .portfolio import main as opportunities

        return opportunities(argv[1:])
    if argv and argv[0] == "simulate":
        from .simulation import main as simulate

        return simulate(argv[1:])
    parser = argparse.ArgumentParser(
        prog="job_scout accessibility",
        epilog="See accessibility simulate --help or accessibility opportunities --help",
    )
    parser.add_argument("action", choices=["analyze"])
    parser.add_argument("--job-id", type=int, required=True)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        with inventory.connection() as db:
            result = analyze(db, args.job_id)
        print(json.dumps(asdict(result), indent=2) if args.json else render(result))
        return 0
    except (OSError, ValueError, sqlite3.Error) as exc:
        print(str(exc), file=sys.stderr)
        return 1
