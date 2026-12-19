"""Private evidence associations. No score, proficiency or inventory updates."""

import argparse
import hashlib
import json
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from typing import Literal, get_args

from .evidence import ExperimentalEvidence, load_evidence
from .experience import Record
from .experience_cli import ROOT as EXPERIENCE
from .experience_cli import _private, load

VERSION = "associations-1"
ROOT = EXPERIENCE.parent / VERSION
Kind = Literal["practical", "theory", "tool", "transferable", "uncertain"]
Source = Literal["cv", "statement"]
Relation = Literal["standalone", "same-study", "program-stage"]


@dataclass(frozen=True)
class Project:
    record_id: str
    group: str
    relation: Relation
    stage: str
    basis: str

    @property
    def work_id(self) -> str:
        """Distinct work within a program, shared identity for duplicate accounts."""
        return self.group if self.relation == "same-study" else self.record_id


@dataclass(frozen=True)
class Link:
    record_id: str
    skill: str
    kind: Kind
    source: Source
    start: int
    quote: str
    rationale: str
    status: Literal["original", "proposed"] = "proposed"

    @property
    def end(self) -> int:
        return self.start + len(self.quote)


def fingerprint(records: Mapping[str, Record]) -> str:
    payload = json.dumps({k: asdict(v) for k, v in records.items()}, sort_keys=True)
    return hashlib.sha256(payload.encode()).hexdigest()


@dataclass(frozen=True)
class Library:
    records: Mapping[str, Record]
    projects: tuple[Project, ...]
    links: tuple[Link, ...]
    revision: int

    def grouped(
        self, skill: str | None = None, *, include_proposals: bool = False
    ) -> dict[str, dict[str, list[Record]]]:
        """Group by program, then work. Never propagate a match to a sibling."""
        selected = {
            x.record_id
            for x in self.links
            if x.skill == skill and (include_proposals or x.source == "cv")
        }
        result: dict[str, dict[str, list[Record]]] = {}
        for p in self.projects:
            if skill is None or p.record_id in selected:
                result.setdefault(p.group, {}).setdefault(p.work_id, []).append(
                    self.records[p.record_id]
                )
        return result

    def report(self, skill: str | None = None) -> str:
        grouped = self.grouped(skill, include_proposals=True)
        lines = [
            "# Private evidence review",
            f"{VERSION} · experience revision {self.revision}",
            "CV links are inherited document mentions. All statement links are proposals. No new association has been user-confirmed.",
            "Counts refer to unique groups and work items. Do not add records, durations or shared outcomes together.",
            "Read the personal statement for attribution and corrections to the CV. Offsets are zero-based, end-exclusive within the named record field.",
            f"{len(grouped)} groups · {sum(map(len, grouped.values()))} work items",
        ]
        proposals = [
            x
            for x in self.links
            if x.status == "proposed" and (skill is None or x.skill == skill)
        ]
        lines.append(f"## Proposals ({len(proposals)})")
        lines.append(
            " | ".join(
                f"{kind} {n}" for kind, n in Counter(x.kind for x in proposals).items()
            )
        )
        lines.append("### Check scope before accepting")
        for x in proposals:
            if x.kind in ("transferable", "uncertain"):
                lines.append(
                    f"- {x.record_id} · {x.kind} · **{x.skill}** — {x.rationale}"
                )
        for group, work in grouped.items():
            lines.append(f"## {group}")
            for work_id, records in work.items():
                lines.append(f"### {work_id} ({len(records)} source records)")
                for row in records:
                    rid = row.experience.experience_id
                    project = next(p for p in self.projects if p.record_id == rid)
                    links = [
                        x
                        for x in self.links
                        if x.record_id == rid and (not skill or x.skill == skill)
                    ]
                    lines.extend(
                        [
                            f"#### {rid} · {project.relation} · {project.stage}",
                            project.basis,
                            f"Confirmed statement ({row.review.reviewed_at})",
                            row.review.personal_contribution or "Missing statement",
                            f"Original CV ({row.experience.evidence.source})",
                            row.experience.evidence.excerpt,
                        ]
                    )
                    for x in links:
                        tag = "existing CV" if x.source == "cv" else "proposed"
                        lines.append(
                            f"- **{x.skill}** · {tag} · {x.kind} · {x.source}[{x.start}:{x.end}] — {x.rationale}"
                        )
                        if x.source == "statement":
                            lines.append("  > " + x.quote)
        return "\n\n".join(lines) + "\n"


def _text(s: str) -> bool:
    return isinstance(s, str) and bool(s.strip())


def validate(lib: Library, inventory: ExperimentalEvidence) -> None:
    if not lib.records or Counter(p.record_id for p in lib.projects) != Counter(
        lib.records.keys()
    ):
        raise ValueError("Exactly one project membership per record required")
    for rid, row in lib.records.items():
        if (
            rid != row.review.experience_id
            or rid != row.experience.experience_id
            or row.review.status != "user-confirmed"
        ):
            raise ValueError("Unverified source")
    groups: dict[str, list[Project]] = {}
    for p in lib.projects:
        if p.relation not in get_args(Relation) or not all(
            map(_text, (p.group, p.stage, p.basis))
        ):
            raise ValueError("Invalid relationship")
        groups.setdefault(p.group, []).append(p)
    for members in groups.values():
        relation = members[0].relation
        if any(p.relation != relation for p in members) or (
            relation == "standalone"
        ) != (len(members) == 1):
            raise ValueError("Inconsistent project grouping")
        if relation == "program-stage" and len(
            {p.stage.casefold().strip() for p in members}
        ) != len(members):
            raise ValueError("Duplicate program stage")
    existing = {
        (k, s) for k, r in lib.records.items() for s in r.experience.competencies
    }
    seen = set()
    for x in lib.links:
        pair = x.record_id, x.skill
        if pair in seen or x.record_id not in lib.records:
            raise ValueError("Duplicate or unknown evidence")
        seen.add(pair)
        if not _text(x.skill) or inventory.lookup(x.skill).status != "exact":
            raise ValueError("Unverified canonical ID")
        if (
            x.kind not in get_args(Kind)
            or x.source not in get_args(Source)
            or not _text(x.rationale)
        ):
            raise ValueError("Invalid association")
        if x.status != ("original" if x.source == "cv" else "proposed"):
            raise ValueError("Unsupported association promotion")
        if (pair in existing) != (x.source == "cv"):
            raise ValueError("Invalid original link attribution")
        record = lib.records[x.record_id]
        text = (
            record.experience.evidence.excerpt
            if x.source == "cv"
            else record.review.personal_contribution
        )
        if (
            not text
            or type(x.start) is not int
            or x.start < 0
            or not _text(x.quote)
            or text[x.start : x.end] != x.quote
        ):
            raise ValueError("Invalid supporting quotation")
    if not existing <= seen:
        raise ValueError("Missing original links")


def read_library() -> Library:
    inv = load_evidence()
    records, revision = load(inv)
    path = ROOT / "map.json"
    _private(ROOT)
    _private(path)
    data = json.loads(path.read_bytes())
    if (
        set(data) != {"version", "revision", "fingerprint", "projects", "links"}
        or data["version"] != VERSION
        or data["revision"] != revision
        or data["fingerprint"] != fingerprint(records)
    ):
        raise ValueError("Incompatible or stale map")
    lib = Library(
        records,
        tuple(Project(**x) for x in data["projects"]),
        tuple(Link(**x) for x in data["links"]),
        revision,
    )
    validate(lib, inv)
    return lib


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["verify", "report"])
    parser.add_argument("--skill", help="Filter report by exact canonical ID")
    args = parser.parse_args(argv)
    try:
        lib = read_library()
        if args.command == "report":
            print(lib.report(args.skill), end="")
        else:
            groups = lib.grouped()
            print(
                len(lib.records),
                "verified records,",
                len(groups),
                "groups,",
                sum(map(len, groups.values())),
                "work items",
            )
            print("Links", dict(Counter(x.source for x in lib.links)))
    except (KeyError, TypeError, ValueError, OSError, AttributeError):
        print("Unable to verify private evidence, associations or project identities.")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
