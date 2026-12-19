"""Experimental employer-only interpretation. No candidate or scoring inputs."""

import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Literal

from job_scout.accessibility import modifiers
from job_scout.skills import extract as demand
from job_scout.skills import taxonomy

VERSION = "employer-1"
Importance = Literal["mandatory", "preferred", "not_required", "uncertain"]
Dimension = Literal["practical", "theoretical", "unspecified", "ambiguous"]


@dataclass(frozen=True)
class Span:
    start: int
    end: int
    text: str


@dataclass(frozen=True)
class Capability:
    name: str
    canonical_id: str | None
    mention: Span
    dimension: Dimension
    threshold: str | None


@dataclass(frozen=True)
class Group:
    members: tuple[Capability, ...]
    operator: Literal["AND", "OR", "AT_LEAST", "unresolved"]
    minimum: int | None
    importance: Importance
    negated: bool
    example: bool
    section: Span | None
    clause: Span
    cue: Span | None
    uncertainty: tuple[str, ...]


@dataclass(frozen=True)
class Interpretation:
    source: str
    groups: tuple[Group, ...]
    stage_evidence: tuple[Span, ...]
    version: str = VERSION


# Surface phrases outside the verified taxonomy never confer a competency ID.
_SPECIAL = (
    "molecular simulation",
    "molecular simulations",
    "biomolecular simulation",
    "computational protein science",
    "biologics discovery or development",
    "predictive modeling",
    "quantum integrated circuit fabrication",
    "quantum algorithms",
    "quantum machine learning",
    "quantum chemistry",
    "quantum optimization",
    "quantum information science",
    "quantum information",
    "hardware-software co-design",
    "hardware/software co-design",
    "HW/SW co-design",
    "generative modeling",
    "probabilistic inference",
    "geometric deep learning",
    "scientific machine learning",
    "optimization",
    "reinforcement learning/control",
    "AI/ML",
    "distributed GPU training workflows",
    "physics",
    "applied mathematics",
    "computer science",
    "a related field",
    "econometrics",
    "accelerator programming model",
    "accelerator programming",
    "systems programming language",
    "object-oriented programming language",
    "ROCm",
    "oneAPI Level Zero",
    "TPU",
    "comparable",
    "equivalent",
    "measurement hardware",
    "automated test equipment",
    "precision measurement",
    "enhanced sampling",
    "free energy methods",
    "OpenMM",
    "AMBER",
    "NAMD",
)
_PHRASES = {demand.key(x) for x in _SPECIAL}
_MATCH = re.compile(
    r"(?<!\w)(?:"
    + "|".join(
        demand.pattern(x)
        for x in sorted(
            _PHRASES | demand.INDEX.keys() | taxonomy.ALIASES.keys(),
            key=lambda x: (-len(x), x),
        )
    )
    + r")(?![\w+#])",
    re.IGNORECASE,
)

# Flattened ATS descriptions often retain only capitalization and spaced dashes.
_HEADER = re.compile(
    r"\b(?:(?P<ignore>compensation|salary bands?|benefits|what we offer|pay range)"
    r"|(?P<optional>preferred (?:qualifications|skills|experience)|nice to have|bonus points if you have)"
    r"|(?P<required>(?:minimum|basic|required) (?:qualifications|requirements|skills)|qualifications required|must have skills)"
    r"|(?P<context>about (?:us|the team|the company|the role)|responsibilities|job summary|who you are|qualifications(?: & requirements)?|requirements|you may be a (?:good|strong) fit if you(?: have)?))\b"
    r"|(?:^|(?<=[.\n])\s*)(?:Preferred|Required|Optional|Must have)(?=\s*:|\s*\n)",
    re.IGNORECASE | re.MULTILINE,
)
_BREAK = re.compile(
    r"(?<=\s)(?=(?-i:Advanced proficiency in|Proficiency in an|Strong knowledge of|Expert knowledge of)\b)|[;!?•\n]|(?<!\be\.g)(?<!\bi\.e)(?<!\bPh\.D)\.(?=\s|$)|\s+-\s+|\b(?:but|however|whereas|while)\b",
    re.IGNORECASE,
)
_STAGE = re.compile(
    r"\b(?:early[- ]career|entry[- ]level|new graduate|senior level)\b", re.IGNORECASE
)
_NEG = r"(?:not (?:strictly )?(?:required|necessary|mandatory|needed)|no (?:prior )?(?:experience|knowledge|background) (?:of|in|with)|need not|do(?:es)? not require|without requiring)"
_PREF = r"(?:preferred|optional|nice to have|bonus|a plus|desirable|preference for)"
_REQ = r"(?:required|mandatory|must(?: have)?|essential|requires?|necessary)"
_EX = r"(?:such as|for example|e\.g\.|including)"
_CUE = re.compile(
    rf"(?<!\w)(?:(?P<neg>{_NEG})|(?P<example>{_EX})|(?P<pref>{_PREF})|(?P<req>{_REQ}))(?!\w)",
    re.IGNORECASE,
)
_JOIN = re.compile(
    r"\s*(?:,\s*)?(?:and/or|and|or|/|&|,)?\s*(?:laboratory\s+)?", re.IGNORECASE
)
_COUNT = re.compile(r"\bat least (one|two|three|\d+)\b", re.IGNORECASE)


def _span(body: str, start: int, end: int) -> Span:
    return Span(start, end, body[start:end])


def _clauses(body: str) -> Iterator[tuple[Span | None, Span]]:
    section = None
    start = 0
    for header in _HEADER.finditer(body):
        if (
            header.group().islower()
            and header.start()
            and body[header.start() - 1] not in "\n."
            and not body[header.end() :].startswith(":")
        ):
            continue
        yield from _split(body, start, header.start(), section)
        section = _span(body, header.start(), header.end())
        start = header.end()
    yield from _split(body, start, len(body), section)


def _split(
    body: str, start: int, end: int, section: Span | None
) -> Iterator[tuple[Span | None, Span]]:
    if section and re.search(
        r"compensation|salary|benefits|what we offer|pay range",
        section.text,
        re.IGNORECASE,
    ):
        return
    for boundary in _BREAK.finditer(body, start, end):
        if body[start : boundary.start()].strip():
            yield section, _span(body, start, boundary.start())
        start = boundary.end()
    if body[start:end].strip():
        yield section, _span(body, start, end)


def _terms(clause: Span) -> Iterator[Capability]:
    for m in _MATCH.finditer(clause.text):
        raw = m.group()
        key = demand.key(raw)
        canonical = taxonomy.ALIASES.get(key) or demand.identify(raw, clause.text)
        if not canonical and key not in _PHRASES:
            continue
        if key in {"comparable", "equivalent"} and not re.search(
            r"\bor\s+$", clause.text[: m.start()], re.IGNORECASE
        ):
            continue
        mode, level = modifiers(clause.text, m.start(), raw)
        prefix = clause.text[: m.start()]
        dimension: Dimension = "unspecified"
        if re.search(
            r"(?:practical and theoretical|theoretical and practical)(?: knowledge| experience)?(?: of| in)? $",
            prefix,
            re.IGNORECASE,
        ):
            dimension = "ambiguous"
        elif mode == "theoretical" or re.search(
            r"theoretical $", prefix, re.IGNORECASE
        ):
            dimension = "theoretical"
        elif mode == "practical" or re.search(
            r"hands-on (?:expertise in |with )$", prefix, re.IGNORECASE
        ):
            dimension = "practical"
        yield Capability(
            canonical or key,
            canonical,
            Span(clause.start + m.start(), clause.start + m.end(), raw),
            dimension,
            level,
        )


def _logic(
    joins: list[str], prefix: str
) -> tuple[Literal["AND", "OR", "AT_LEAST", "unresolved"], int | None]:
    counts = list(_COUNT.finditer(prefix))
    if joins and counts:
        n = counts[-1][1].lower()
        minimum = int(n) if n.isdigit() else {"one": 1, "two": 2, "three": 3}[n]
        if minimum > len(joins) + 1 or not minimum:
            return "unresolved", None
        return ("AT_LEAST" if minimum > 1 else "OR"), minimum
    if not joins:
        return "AND", 1
    connectors = {x.strip(", ").lower() for x in joins}
    if connectors & {"and", "&"} and connectors & {"or", "/", "and/or"}:
        return "unresolved", None
    if any(re.search(r"\bor\b|/", x, re.IGNORECASE) for x in joins):
        return "OR", 1
    if any(re.search(r"\band\b|&", x, re.IGNORECASE) for x in joins):
        return "AND", len(joins) + 1
    return "unresolved", None


def _group(
    section: Span | None,
    clause: Span,
    members: list[Capability],
    joins: list[str],
    left: int,
    right: int,
) -> Group:
    start = members[0].mention.start - clause.start
    end = members[-1].mention.end - clause.start
    prefix = clause.text[left:start]
    suffix = clause.text[end:right]
    op, minimum = _logic(joins, prefix)
    before = list(_CUE.finditer(prefix))
    # A trailing predicate for the preceding group does not govern this one.
    if (
        left
        and before
        and re.match(
            r"\s*(?:(?:is|are)\s+)?"
            + re.escape(before[0].group())
            + r"\s*(?:,|and\b|or\b)",
            prefix,
            re.IGNORECASE,
        )
    ):
        before.pop(0)
    if before and re.search(
        r"\b(?:is|are|was)\s+$", prefix[: before[-1].start()], re.IGNORECASE
    ):
        before.pop()
    after = _CUE.search(suffix)
    cue = None
    reason = []
    importance: Importance = "uncertain"
    header = section.text.strip().lower() if section else ""
    if header.startswith(("preferred", "nice", "bonus", "optional")):
        importance = "preferred"
    elif header.startswith(
        (
            "required",
            "basic",
            "minimum",
            "must",
            "qualifications required",
            "requirements",
        )
    ):
        importance = "mandatory"
    kind = None
    if (
        after
        and re.fullmatch(
            r"\s*(?:(?:is|are|experience|skills?|knowledge|proficiency|background|would be)\s+)*",
            suffix[: after.start()],
            re.IGNORECASE,
        )
        and after.lastgroup != "example"
    ):
        cue = _span(clause.text, end + after.start(), end + after.end())
        kind = after.lastgroup
    elif before:
        m = before[-1]
        cue = _span(clause.text, left + m.start(), left + m.end())
        kind = m.lastgroup
    elif left and re.fullmatch(r"\s*(?:and|&)\s+(?:either\s+)?", prefix, re.IGNORECASE):
        # Shared introductory modal across separately bound alternatives.
        modal = re.search(r"\bmust(?: have)?\b", clause.text[:left], re.IGNORECASE)
        if modal:
            kind = "req"
            cue = _span(clause.text, modal.start(), modal.end())
    if cue:
        cue = Span(clause.start + cue.start, clause.start + cue.end, cue.text)
    if (
        kind == "neg"
        or re.search(r"\bno (?:prior )?$", prefix, re.IGNORECASE)
        or (
            kind == "req"
            and re.search(
                r"\bno (?:prior )?(?:knowledge|experience|background) (?:in|of|with) $",
                prefix,
                re.IGNORECASE,
            )
        )
    ):
        importance = "not_required"
    elif kind == "example":
        importance = "uncertain"
        reason.append("illustrative list")
    elif kind == "pref":
        importance = "preferred"
    elif kind == "req":
        importance = "mandatory"
    if (
        re.search(r"\b(?:may|might|could|possibly)\b", prefix + suffix, re.IGNORECASE)
        and importance != "not_required"
    ):
        importance = "uncertain"
        reason.append("conditional wording")
    if not kind and re.search(
        r"\b(?:we use|our (?:team|stack|platform) (?:uses|includes)|we work with)\b",
        prefix,
        re.IGNORECASE,
    ):
        importance = "uncertain"
        reason.append("employer context")
    if re.search(r"^\s*,?\s*or\s+\w", suffix, re.IGNORECASE) or re.search(
        r"\bor\s+$", prefix, re.IGNORECASE
    ):
        op, minimum = "unresolved", None
    if op == "unresolved" and importance == "mandatory":
        importance = "uncertain"
    if importance == "uncertain":
        reason.append("importance unresolved")
    if op == "unresolved" or any(
        m.name in {"comparable", "equivalent", "a related field"} for m in members
    ):
        reason.append("open or unresolved alternatives")
    if any(m.threshold is None for m in members):
        reason.append("threshold unspecified for one or more terms")
    if any(m.dimension == "ambiguous" for m in members):
        reason.append("mixed dimensions")
    if any(m.canonical_id is None for m in members):
        reason.append("unmapped terminology")
    return Group(
        tuple(members),
        op,
        minimum,
        importance,
        importance == "not_required",
        kind == "example",
        section,
        clause,
        cue,
        tuple(reason),
    )


def interpret(body: str, *, source: str) -> Interpretation:
    """Return exact character offsets into the supplied unmodified description."""
    groups = []
    stages = []
    for section, clause in _clauses(body):
        if not re.search(
            r"\$|salary|compensation|benefits|pay band", clause.text, re.IGNORECASE
        ) and re.search(
            r"\b(?:role|position|candidates?|applicants?|seeking|hiring|welcome)\b",
            clause.text,
            re.IGNORECASE,
        ):
            for m in _STAGE.finditer(clause.text):
                stages.append(
                    _span(body, clause.start + m.start(), clause.start + m.end())
                )
        terms = list(_terms(clause))
        if not terms:
            continue
        joins = []
        first = 0
        for i in range(1, len(terms) + 1):
            last = terms[i - 1].mention.end
            next_start = terms[i].mention.start if i < len(terms) else clause.end
            link = body[last:next_start]
            # Bind adjacent slash pairs more tightly than a preceding 'and'.
            slash_next = (
                i + 1 < len(terms)
                and body[terms[i].mention.end : terms[i + 1].mention.start].strip()
                == "/"
            )
            if (
                i < len(terms)
                and link.strip()
                and _JOIN.fullmatch(link)
                and not (
                    link.strip().lower() in ("and", "&")
                    and (slash_next or "/" in joins)
                )
            ):
                joins.append(link.strip())
                continue
            left = terms[first - 1].mention.end - clause.start if first else 0
            groups.append(
                _group(
                    section,
                    clause,
                    terms[first:i],
                    joins,
                    left,
                    next_start - clause.start,
                )
            )
            first = i
            joins = []
    return Interpretation(source, tuple(groups), tuple(stages))
