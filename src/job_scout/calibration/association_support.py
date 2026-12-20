"""Offline evidence triage. Derived findings never become association reviews."""

import argparse
import hashlib
import json
import os
import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import asdict, dataclass, replace
from typing import Literal

from . import association_reviews as reviews
from .associations import Kind
from .evidence import ExperimentalEvidence, load_evidence
from .experience_cli import _private
from .qualification import Contracts, Reference

VERSION = "support-1"
ROOT = reviews.ROOT.parent / VERSION
Status = Literal["supported", "clarification", "unsupported"]


@dataclass(frozen=True)
class Rule:
    skill: str
    kind: Kind
    scope: str
    # All predicates must match within the cited span, each in an attributed sentence.
    predicates: tuple[str, ...]


def rule(skill: str, scope: str, *predicates: str, kind: Kind = "practical") -> Rule:
    return Rule(skill, kind, scope, predicates)


# Match actions and objects, not project IDs, proposed rationales or skill ratings.
RULES = (
    rule(
        "computational pipelines",
        "Pipeline implementation and maintenance.",
        r"(?:developed|built|maintained).{0,60}data[- ]processing pipelines?",
    ),
    rule(
        "research software",
        "Integration in research software. No authorship of supplied algorithms.",
        r"(?:developed|maintained).{0,90}pipelines?",
        r"implemented.{0,60}integration.{0,100}research",
    ),
    rule(
        "decision trees",
        "Decision-tree application only. Boosting variant unspecified.",
        r"(?:developed|implemented|trained).{0,40}decision trees?",
    ),
    rule(
        "feature engineering",
        "Adding model input variables.",
        r"(?:extended|improved).{0,80}introducing.{0,60}variables into (?:the )?(?:bdt|model)",
    ),
    rule(
        "model evaluation",
        "Measured comparison with a baseline.",
        r"extended.{0,120}variables into (?:the )?(?:bdt|model)",
        r"achieved.{0,90}metric.{0,60}(?:relative to|compared with)",
    ),
    rule(
        "model evaluation",
        "Threshold evaluation and validation within the stated simulation scope.",
        r"optimized.{0,40}classification thresholds.{0,80}evaluated",
        r"validated.{0,50}framework",
    ),
    rule(
        "monte carlo",
        "Applied simulation using existing methods.",
        r"(?:performed|ran|generated).{0,50}monte carlo",
    ),
    rule(
        "uncertainty quantification",
        "Sensitivity to one varied assumption only. No general uncertainty propagation claim.",
        r"performed.{0,50}sensitivity study",
        r"quantified variations",
    ),
    rule(
        "computational physics",
        "Simulation and parameter sensitivity in particle physics.",
        r"performed.{0,90}(?:supersymmetry|particle physics)",
        r"generated.{0,100}simulation",
    ),
    rule(
        "computational physics",
        "Computational reinterpretation of supplied physics models.",
        r"contributed.{0,100}(?:leptons|particles).{0,50}recasting",
        r"worked with.{0,120}implemented",
    ),
    rule(
        "device testing",
        "Digital test implementation within a collaboration. Excludes collaborators' work.",
        r"collaborated.{0,120}testing software.{0,50}chips",
        r"developed.{0,25}digital testing",
    ),
    rule(
        "device testing",
        "Use of functional testing in experiments.",
        r"used.{0,50}functional[- ]testing procedure",
        r"optimized.{0,120}device functions",
    ),
    rule(
        "device characterization",
        "Device response and acceptance criteria. Yield does not establish classification accuracy.",
        r"characterized device responses.{0,100}thresholds",
    ),
    rule(
        "statistics",
        "Statistical acceptance criteria only.",
        r"characterized.{0,150}statistical.{0,90}standard deviations",
    ),
    rule(
        "radiation studies",
        "Experimental monitoring during irradiation.",
        r"implemented.{0,100}radiation experiments",
    ),
    rule(
        "radiation studies",
        "Simulated radiation environment and particle analysis.",
        r"developed.{0,150}radiation environment",
        r"analyzed.{0,50}particles",
    ),
    rule(
        "radiation studies",
        "Model-based exposure estimate using experimental inputs.",
        r"combined.{0,130}radiation fluxes.{0,50}estimate",
    ),
    rule(
        "scientific instrumentation",
        "Experimental readout and monitoring routines.",
        r"implemented.{0,100}data[- ]acquisition.{0,80}readout",
    ),
    rule(
        "scientific instrumentation",
        "Instrument commissioning and hardware automation only.",
        r"commissioned.{0,70}station.{0,60}hardware[- ]control",
    ),
    rule(
        "data visualization",
        "Generated plots from measurements.",
        r"replaced.{0,180}generation of.{0,25}plots",
    ),
    rule(
        "data visualization",
        "Produced plots. No attribution of underlying statistical algorithms.",
        r"produced.{0,90}plots",
    ),
    rule(
        "semiconductor characterization",
        "Processing and visualization of characterization measurements only.",
        r"developed.{0,90}workflow.{0,50}semiconductor characterization",
    ),
    rule(
        "geant4",
        "Simulation tool usage.",
        r"(?:developed|used|ran).{0,30}geant4.{0,50}simulation",
        kind="tool",
    ),
    rule(
        "monte carlo particle transport",
        "Used established particle transport methods.",
        r"constructed.{0,100}simulated interactions.{0,60}(?:protons|neutrons)",
        r"used.{0,80}monte carlo",
    ),
    rule(
        "html",
        "Web application tool usage.",
        r"(?:developed|built).{0,90}application using.{0,35}\bhtml",
        kind="tool",
    ),
    rule(
        "css",
        "Web application tool usage.",
        r"(?:developed|built).{0,90}application using.{0,45}\bcss",
        kind="tool",
    ),
    rule(
        "particle physics",
        "Subject knowledge through research and literature review.",
        r"worked.{0,170}particle physics",
        r"reviewed.{0,100}analyses",
        kind="theory",
    ),
    rule(
        "computational research",
        "Implemented published criteria within a research framework. Later outcomes excluded.",
        r"collected.{0,50}implemented.{0,100}computational framework",
    ),
    *(
        rule(
            name,
            "Direct framework use only.",
            rf"(?:trained|implemented|built)\b.{{0,60}}\b(?:using|with|in) {name}",
            kind="tool",
        )
        for name in ("tensorflow", "pytorch")
    ),
    rule(
        "python",
        "Project implementation language.",
        r"(?:developed|implemented|built).{0,40}python.{0,40}(?:project|software|application|pipeline)",
        kind="tool",
    ),
    rule(
        "gbm",
        "Price simulation under the named stochastic model.",
        r"developed.{0,160}geometric brownian motion",
        r"implemented.{0,70}simulations under both models",
    ),
    rule(
        "garch",
        "Implemented a conditional variance model.",
        r"(?:retrieved|implemented).{0,100}garch.{0,45}variance model",
    ),
    rule(
        "numerical optimization",
        "Applied a constrained optimizer.",
        r"(?:retrieved|implemented|used).{0,200}using constrained.{0,30}optimization",
    ),
    rule(
        "monte carlo option pricing",
        "Simulated option pricing only. No live trading.",
        r"implemented monte carlo.{0,120}option prices",
    ),
    rule(
        "statistical inference",
        "Implemented likelihood estimation for this model only.",
        r"(?:retrieved|implemented).{0,150}maximum[- ]likelihood estimation",
    ),
    rule(
        "machine learning",
        "ML implementation for research.",
        r"developed.{0,50}(?:ml|machine learning) framework",
        r"built.{0,100}(?:gnns|neural networks)",
    ),
    rule(
        "wafer testing",
        "Commissioning and integration only. Excludes downstream production testing by others.",
        r"commissioned.{0,40}wafer[- ]probing station",
        r"integrated.{0,90}testing software",
    ),
)


@dataclass(frozen=True)
class Finding:
    reference: Reference
    status: Status
    kind: Kind
    reason: str
    corroboration: Reference | None = None
    rule_id: str | None = None
    origin: Literal["automatic"] = "automatic"


def _sentences(quote: str) -> list[str]:
    return [
        re.sub(
            r"^(?:i |personally |independently |solely )",
            "",
            s.strip().lower().partition(" rather than ")[0].partition(", while ")[0],
        )
        for s in re.split(r"(?<=[.!?])\s+|;\s*", quote)
    ]


def _classify(ref: Reference, inv: ExperimentalEvidence, statement: str) -> Finding:
    x = ref.link

    def result(status: Status, reason: str) -> Finding:
        return Finding(ref, status, x.kind, reason)

    if x.kind in ("uncertain", "transferable"):
        return result(
            "clarification", "A proposed inference or transfer needs scope review."
        )
    if x.source != "statement" or ref.status != "proposed":
        raise ValueError("Expected an outstanding statement proposal")
    # Do not use a truncated quotation detached from its subject or negation.
    if (
        statement[: x.start].strip() and statement[: x.start].strip()[-1] not in ".!?"
    ) or (x.end < len(statement.rstrip()) and x.quote.rstrip()[-1] not in ".!?"):
        return result("clarification", "Quotation omits surrounding clause context.")
    # Recheck surrounding attribution even when the stored quote is narrower.
    token = re.escape(x.skill)
    if re.search(
        r"\b(?:never|did not|didn.t|no experience (?:with|in))\s+(?:(?:use|implement|perform|develop|build|run)\s+)?(?:a |the )?"
        + token
        + r"\b",
        statement,
        re.IGNORECASE,
    ):
        return result(
            "unsupported", "Explicit denial of this activity in the verified statement."
        )
    sentences = _sentences(x.quote)
    terms = [r for r in RULES if r.skill == x.skill and r.kind == x.kind]
    for r in terms:
        if all(
            any(
                re.match(pattern + r"\b", s)
                and not re.search(
                    r"\b(?:never|without|not|didn.t|instead of|planned|proposed|hypothetical|someone else|another team|would|could|might|considered|rather than|documentation|tutorial|proposal|mock|only observed|attempted|failed to)\b",
                    s,
                )
                for s in sentences
            )
            for pattern in r.predicates
        ):
            competency = inv.competencies[x.skill]
            level = (
                competency.theoretical if x.kind == "theory" else competency.practical
            )
            if level.confirmed and level.level == "none":
                return result(
                    "clarification",
                    "Action conflicts with confirmed absence. Check attribution without changing proficiency.",
                )
            return replace(
                result("supported", r.scope),
                rule_id=hashlib.sha256(
                    json.dumps(asdict(r), sort_keys=True).encode()
                ).hexdigest()[:16],
            )
    if not terms:
        return result(
            "clarification", "No audited action rule for this competency and kind."
        )
    return result(
        "unsupported",
        "No qualifying personal action for this exact competency in the cited text.",
    )


def classify(
    inv: ExperimentalEvidence, history: reviews.Reviews
) -> tuple[Finding, ...]:
    contracts = Contracts(inv, history)
    rows = history.library.records
    findings = []
    for ref in contracts.references.values():
        if ref.status == "proposed":
            statement = rows[ref.link.record_id].review.personal_contribution
            if not statement:
                raise ValueError("Missing verified contribution")
            findings.append(_classify(ref, inv, statement))
    # An explicit same-study cross-reference may corroborate tool use once.
    for i, f in enumerate(findings):
        r = f.reference
        if (
            f.kind != "tool"
            or f.status != "unsupported"
            or "denial" in f.reason
            or re.search(
                r"\b(?:never|without|did not|not using)\b", r.link.quote, re.IGNORECASE
            )
            or r.project.relation != "same-study"
        ):
            continue
        for other in findings:
            a = other.reference
            if (
                other.status == "supported"
                and other.kind == "tool"
                and not other.corroboration
                and r.project.group == a.project.group
                and r.link.skill == a.link.skill
                and re.match(
                    r"(?:this (?:record|entry) describes the |the )same\s+"
                    + re.escape(r.link.skill)
                    + r"\b.{0,90}\bstudy\b.{0,50}"
                    + re.escape(a.link.record_id)
                    + r"\b",
                    r.link.quote,
                    re.IGNORECASE,
                )
            ):
                findings[i] = replace(
                    f,
                    status="supported",
                    reason="Explicit duplicate study reference. Tool use corroborated by primary record only.",
                    corroboration=a,
                    rule_id="explicit-study-reference",
                )
                break
    return tuple(findings)


def projects(findings: Sequence[Finding], skill: str | None = None) -> tuple[str, ...]:
    return tuple(
        sorted(
            {
                f.reference.project.group
                for f in findings
                if f.status == "supported"
                and (skill is None or f.reference.link.skill == skill)
            }
        )
    )


def report(findings: Sequence[Finding], history: reviews.Reviews) -> str:
    lines = [
        "# Evidence support review",
        VERSION + " · derived from verified statements only",
        "Automatic findings are not user confirmations or proficiency levels. Quotations use zero-based, end-exclusive offsets in the confirmed contribution. Limits in the full statements apply throughout.",
        f"{len(findings)} proposals · {len(projects(findings))} represented project groups. Count each group once per competency.",
        "## Earlier user decisions (excluded from automatic classification)",
    ]
    for d in history.current().values():
        lines.append(
            f"- {d.record_id} · {d.skill} · **{d.outcome}** — {d.contribution} {d.limitation}"
        )
    for status in ("clarification", "unsupported", "supported"):
        subset = [f for f in findings if f.status == status]
        lines.append(f"## {status.title()} ({len(subset)})")
        for f in subset:
            ref = f.reference
            x = ref.link
            lines.extend(
                [
                    f"### {x.skill} · {f.kind} · {x.record_id}",
                    f"{ref.project.group} / {ref.project.stage} · statement [{x.start}:{x.end}] · {f.rule_id or 'no positive rule'}",
                    f.reason,
                    "Original mapping scope — " + x.rationale,
                    "> " + x.quote,
                ]
            )
            if f.corroboration:
                lines.append(
                    "Primary evidence — "
                    + f.corroboration.link.record_id
                    + " (no separate credit)"
                )
    lines.append("## Complete statement context")
    for k, r in history.library.records.items():
        lines.extend(
            [f"### {k}", r.review.personal_contribution or "No personal statement"]
        )
    return "\n\n".join(lines) + "\n"


def publish(
    findings: tuple[Finding, ...],
    history: reviews.Reviews,
    inventory: ExperimentalEvidence,
) -> str:
    """Only publish replayable results. Preserve previous runs on input changes."""
    if classify(inventory, history) != findings:
        raise ValueError("Classification does not match the evidence")
    data = {
        "version": VERSION,
        "reviews": [[asdict(d) for d in batch] for batch in history.history],
        "taxonomy": inventory.taxonomy_version,
        "inputs": hashlib.sha256(
            json.dumps(asdict(history), sort_keys=True).encode()
        ).hexdigest(),
        "rules": [asdict(r) for r in RULES],
        "results": [asdict(f) for f in findings],
    }
    text = report(findings, history)
    digest = hashlib.sha256(
        (json.dumps(data, sort_keys=True) + text).encode()
    ).hexdigest()
    ROOT.mkdir(mode=0o700, exist_ok=True)
    _private(ROOT)
    folder = ROOT / digest[:16]
    folder.mkdir(mode=0o700, exist_ok=True)
    _private(folder)
    for name, content in (
        ("results.json", json.dumps(data, indent=2, ensure_ascii=False)),
        ("review.md", text),
    ):
        path = folder / name
        if not path.exists():
            with open(
                os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb"
            ) as fp:
                fp.write(content.encode())
        _private(path)
        if path.read_bytes() != content.encode():
            raise ValueError("Existing artifact differs")
    return str(folder)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--export",
        action="store_true",
        help="Save a private, versioned report and JSON",
    )
    args = parser.parse_args(argv)
    inv = load_evidence()
    history = reviews.read()
    findings = classify(inv, history)
    print(
        VERSION,
        dict(Counter(f.status for f in findings)),
        len(projects(findings)),
        "groups",
    )
    if args.export:
        print(publish(findings, history, inv))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
