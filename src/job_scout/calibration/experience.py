"""Private, extractive CV evidence. No rating inference or database writes."""

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from job_scout.calibration.evidence import ExperimentalEvidence
from job_scout.skills import cleanup, extract, taxonomy

VERSION = "experience-1"
CVS = Path("private/vi-b/cvs")
Status = Literal["draft", "user-confirmed", "rejected"]
Context = Literal["academic", "industry", "national-lab", "unknown"]
Answer = Literal["yes", "no", "unknown"]
Category = Literal[
    "software development",
    "experimental work",
    "academic research",
    "industry research",
    "research",
    "project",
]


@dataclass(frozen=True)
class Citation:
    source: str
    sha256: str
    start: int
    end: int
    excerpt: str


@dataclass(frozen=True)
class Experience:
    experience_id: str
    heading: Citation
    evidence: Citation
    category: Category
    context: Context
    responsibility: str
    contribution: Literal[
        "individual wording", "collaborative wording", "project only", "unknown"
    ]
    documented_outcomes: tuple[str, ...]
    competencies: tuple[str, ...]
    uncertainty: tuple[str, ...]
    provenance: str = "CV text, unverified author claim"


@dataclass(frozen=True)
class Review:
    experience_id: str
    status: Status = "draft"
    context: Context = "unknown"
    production_deployment: Answer = "unknown"
    leadership: Answer = "unknown"
    duration_months: int | None = None
    personal_contribution: str | None = None
    reviewed_at: str | None = None


@dataclass(frozen=True)
class Record:
    experience: Experience
    review: Review


def _links(text: str, inventory: ExperimentalEvidence) -> tuple[str, ...]:
    # Longest surface form wins. Do not traverse taxonomy relationships.
    text = cleanup.COMPOSITE_PATTERN.sub(" ", " ".join(text.split()))
    if re.search(
        r"\b(?:no experience|did not|never used|without using|not familiar)\b",
        text,
        re.IGNORECASE,
    ):
        return ()
    hits = []
    for matcher in (taxonomy.EXTRA, extract.MATCH):
        for m in matcher.finditer(text):
            skill = (
                taxonomy.ALIASES.get(extract.key(m[0]))
                if matcher is taxonomy.EXTRA
                else extract.identify(m[0], text)
            )
            if skill:
                hits.append((m.start(), -len(m[0]), skill))
    # Include literal multiword inventory IDs outside both extraction vocabularies.
    for name in (
        set(inventory.competencies)
        - extract.FAMILY.keys()
        - set(taxonomy.ALIASES.values())
    ):
        if " " in name:
            for m in re.finditer(
                r"(?<!\w)" + re.escape(name) + r"(?!\w)", text, re.IGNORECASE
            ):
                hits.append((m.start(), -len(m[0]), name))
    result = set()
    end = 0
    for pos, negative_length, skill in sorted(hits):
        if pos < end:
            continue
        end = pos - negative_length
        if inventory.lookup(skill).status == "exact":
            result.add(skill)
    return tuple(sorted(result))


def _record(
    heading: Citation, body: Citation, project: bool, inventory: ExperimentalEvidence
) -> Experience:
    text = body.excerpt
    category: Category = "project" if project else "research"
    context: Context = "unknown"
    if re.search(r"\buniversity\b", heading.excerpt, re.IGNORECASE):
        context = "academic"
        category = "academic research"
    elif re.search(r"\bnational laborator(?:y|ies)\b", heading.excerpt, re.IGNORECASE):
        context = "national-lab"
    if re.search(
        r"\b(?:device testing|data acquisition|semiconductor|measurement|experimental data)\b",
        text,
        re.IGNORECASE,
    ):
        category = "experimental work"
    elif re.search(
        r"\b(?:software|pipelines|web tool|programming)\b", text, re.IGNORECASE
    ):
        category = "software development"
    contribution: Literal[
        "individual wording", "collaborative wording", "project only", "unknown"
    ] = "unknown"
    if re.match(r"(?:we |our |collaborated|contributed|the team)", text, re.IGNORECASE):
        contribution = "collaborative wording"
    elif project:
        contribution = "project only"
    elif re.match(
        r"(?:built|developed|designed|engineered|ran|performed|reanalyzed|surveyed|implemented|maintained)\b",
        text,
        re.IGNORECASE,
    ):
        contribution = "individual wording"
    # Retain entire clauses including qualifiers, units and attribution.
    outcomes = tuple(
        sentence
        for sentence in re.split(r"(?<=[.!?])\s+", text)
        if re.search(
            r"\d(?:[+%]|x\b|\s+(?:minutes|expected))|\b(?:trillions|millions|billions|reduced|improving|outperforming|cutting|identifying|achieved)\b",
            sentence,
            re.IGNORECASE,
        )
    )
    key = f"{body.source}\x00{heading.excerpt}\x00{text}"
    identifier = "EXP-" + hashlib.sha256(key.encode()).hexdigest()[:16]
    caveats = [
        "Document wording alone does not verify deployment, leadership or duration."
    ]
    if contribution != "individual wording":
        caveats.append("Individual scope requires confirmation.")
    if context == "unknown":
        caveats.append("Institutional context unverified.")
    return Experience(
        identifier,
        heading,
        body,
        category,
        context,
        text,
        contribution,
        outcomes,
        _links(text, inventory),
        tuple(caveats),
    )


def extract_cv(path: Path, inventory: ExperimentalEvidence) -> list[Experience]:
    """Parse dated headings and wrapped bullets in supported CV sections."""
    if path.is_symlink() or not path.is_file() or path.suffix != ".txt":
        raise ValueError("Expected a regular CV text file")
    raw = path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    body = raw.decode("utf-8")

    def cite(start: int, end: int) -> Citation:
        return Citation(path.name, digest, start, end, body[start:end])

    result = []
    active = project = False
    heading = None
    start = None
    end = 0
    for line in re.finditer(r"[^\r\n]+", body):
        text = line[0].strip()
        if not text:
            continue
        bullet = re.match(r"[●•*-]\s+", text)
        section = text.rstrip(":").upper()
        header = section in {
            "WORK EXPERIENCE",
            "RESEARCH EXPERIENCE",
            "EXPERIENCE",
            "SELECTED PROJECTS",
            "PROJECTS",
        }
        stop = not bullet and (
            header or bool(re.fullmatch(r"[A-Z][A-Z &/]{2,}:?", text))
        )
        dated = not bullet and re.search(
            r"\b(?:19|20)\d{2}(?:\s*[-–—]\s*(?:present|current))?$", text, re.IGNORECASE
        )
        if (stop or dated or bullet) and start is not None and heading:
            result.append(_record(heading, cite(start, end), project, inventory))
            start = None
        if stop:
            active = header
            project = section.endswith("PROJECTS")
            heading = None
            continue
        if not active:
            continue
        offset = line.start() + line[0].index(text)
        end = offset + len(text)
        if dated:
            heading = cite(offset, end)
        elif bullet and heading:
            start = offset + bullet.end()
    if start is not None and heading:
        result.append(_record(heading, cite(start, end), project, inventory))
    if not result:
        raise ValueError("No supported dated CV bullets found")
    return result
