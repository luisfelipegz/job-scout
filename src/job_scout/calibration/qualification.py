"""Closed, offline evidence contracts. No job scoring or eligibility decisions."""

import hashlib
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Literal, get_args

from . import association_reviews as reviews
from . import associations
from .association_reviews import Pair
from .evidence import Competency, ExperimentalEvidence, load_evidence

VERSION = "qualification-evidence-1"
Scope = Literal["direct", "transferable", "restricted"]
Status = Literal[
    "direct", "transferable", "restricted", "rejected", "proposed", "original"
]


class InvalidEvidence(ValueError):
    """A claim cannot be traced to the current verified source."""


@dataclass(frozen=True)
class Reference:
    """For audit only. A confirmed experience is not an association decision."""

    link: associations.Link
    project: associations.Project
    source_sha256: str
    experience_revision: int
    decision_revision: int | None
    status: Status


@dataclass(frozen=True)
class Claim:
    """Only the reviewed contribution, inseparable from its limitation."""

    reference: Reference
    contribution: str
    limitation: str


@dataclass(frozen=True)
class Requirement:
    """Request evidence at one scope, never equivalence to a job qualification."""

    skill: str
    scope: Scope = "direct"
    minimum_projects: int = 1


@dataclass(frozen=True)
class Result:
    requirement: Requirement
    status: Literal["established", "not established"]
    projects: tuple[str, ...]
    claims: tuple[Claim, ...]
    version: str = VERSION


class Contracts:
    """Index verified, immutable values once. Construct from trusted local data only."""

    def __init__(self, inventory: ExperimentalEvidence, history: reviews.Reviews):
        lib = history.library
        associations.validate(lib, inventory)
        revisions = {}
        for number, batch in enumerate(history.history, 1):
            reviews.validate(lib, batch)
            for event in batch:
                revisions[event.pair] = number
        current = history.current()
        projects = {p.record_id: p for p in lib.projects}
        refs = {}
        claims = {}
        for link in lib.links:
            key = link.record_id, link.skill
            row = lib.records[link.record_id]
            decision = current.get(key)
            text = (
                row.review.personal_contribution
                if link.source == "statement"
                else row.experience.evidence.excerpt
            )
            if not text:
                raise InvalidEvidence("Missing cited field")
            ref = Reference(
                link,
                projects[link.record_id],
                hashlib.sha256(text.encode()).hexdigest(),
                lib.revision,
                revisions.get(key),
                decision.outcome if decision else link.status,
            )
            refs[key] = ref
            if decision and decision.outcome in get_args(Scope):
                claims[key] = Claim(ref, decision.contribution, decision.limitation)
        self.references: Mapping[Pair, Reference] = MappingProxyType(refs)
        self._claims: Mapping[Pair, Claim] = MappingProxyType(claims)
        self._inventory = inventory

    @classmethod
    def local(cls) -> "Contracts":
        """Verify CV, experience history, association map and review revisions."""
        return cls(load_evidence(), reviews.read())

    def competency(self, skill: str) -> Competency:
        if type(skill) is not str:
            raise InvalidEvidence("Expected canonical competency ID")
        match = self._inventory.lookup(skill)
        if (
            match.status != "exact"
            or not match.evidence
            or match.evidence.canonical_id != skill
        ):
            raise InvalidEvidence("Unknown or ambiguous competency")
        return match.evidence

    def validate_rating(self, rating: Competency) -> None:
        if type(rating) is not Competency or rating != self.competency(
            rating.canonical_id
        ):
            raise InvalidEvidence(
                "Inventory rating, confirmation or provenance mismatch"
            )

    def claim(self, record_id: str, skill: str) -> Claim:
        self.competency(skill)
        if type(record_id) is not str:
            raise InvalidEvidence("Invalid experience ID")
        claim = self._claims.get((record_id, skill))
        if claim is None:
            raise InvalidEvidence("No currently accepted association for this pair")
        return claim

    def validate_claim(self, candidate: Claim) -> None:
        if (
            type(candidate) is not Claim
            or type(candidate.reference) is not Reference
            or type(candidate.reference.link) is not associations.Link
        ):
            raise InvalidEvidence("Malformed citation")
        link = candidate.reference.link
        if (
            type(link.start) is not int
            or type(candidate.reference.experience_revision) is not int
            or type(candidate.reference.decision_revision) is not int
            or candidate != self.claim(link.record_id, link.skill)
        ):
            raise InvalidEvidence("Source, decision, attribution or project mismatch")

    def projects(self, claims: Iterable[Claim]) -> tuple[str, ...]:
        """Count one independent program even across several skills and stages."""
        groups = set()
        for claim in claims:
            self.validate_claim(claim)
            groups.add(claim.reference.project.group)
        return tuple(sorted(groups))

    def evaluate(self, requirement: Requirement) -> Result:
        if type(requirement) is not Requirement:
            raise InvalidEvidence("Invalid requirement")
        self.competency(requirement.skill)
        if (
            requirement.scope not in get_args(Scope)
            or type(requirement.minimum_projects) is not int
            or requirement.minimum_projects < 1
        ):
            raise InvalidEvidence("Invalid scope or project minimum")
        matches = tuple(
            c
            for (_, skill), c in self._claims.items()
            if skill == requirement.skill and c.reference.status == requirement.scope
        )
        groups = self.projects(matches)
        return Result(
            requirement,
            "established"
            if len(groups) >= requirement.minimum_projects
            else "not established",
            groups,
            matches,
        )

    def validate_result(self, result: Result) -> None:
        if (
            type(result) is not Result
            or type(result.requirement) is not Requirement
            or result != self.evaluate(result.requirement)
        ):
            raise InvalidEvidence("Inconsistent qualification evidence")
        for claim in result.claims:
            self.validate_claim(claim)
