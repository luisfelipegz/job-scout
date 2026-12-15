"""Read-only Markdown reports and traceable description excerpts."""

import argparse
import sqlite3
from collections import Counter
from collections.abc import Sequence

from job_scout.discovery import AREAS

from .extract import FAMILY, INDEX, VERSION, key
from .market import Demand, Posting, Snapshot, demand, load

LIMITS = {
    "quantitative": "Trading strategy names may describe a desk rather than the role.",
    "statistics": "Degree subjects are weak evidence. General analysis can include reporting.",
    "ml": "Product descriptions and framework alternatives can resemble requirements.",
    "research": "Lab techniques outside the controlled vocabulary are undercounted.",
    "physics": "A physical domain can describe the application rather than required expertise.",
    "instrumentation": "Tool acronyms and adjacent engineering teams may mislead.",
    "modeling": "Simulation can refer to software products rather than numerical methods.",
    "scientific_software": "Languages in example stacks need not be individually mandatory.",
}


def ref(p: Posting) -> str:
    name = (
        " ".join(f"#{p.id} {p.employer} — {p.job.title}".split())
        .replace("|", "/")
        .replace("[", "(")
        .replace("]", ")")
    )
    return f"[{name}](<{p.job.url}>)"


def table(posts: list[Posting], top: int, area: str | None = None) -> list[str]:
    subset = [p for p in posts if not area or area in p.areas]
    usable = [p for p in subset if p.quality == "usable"]
    ranked = demand(subset)
    clusters: Counter[str] = Counter()
    for p in usable:
        clusters.update(
            sorted({FAMILY[k] for k, e in p.evidence.items() if e.kind != "context"})
        )
    lines = [
        f"## {area or 'Overall'} · top {top}",
        "",
        f"{len(subset)} unique posts from {len({p.employer for p in subset})} employers. Analyzed {len(usable)}, including {sum(p.recommended for p in usable)} recommended and {sum(p.actionable for p in usable)} actionable.",
        "",
        "Leading clusters by unique posts — "
        + ", ".join(f"{c} ({n})" for c, n in clusters.most_common(5)),
        "",
    ]
    if area:
        lines.extend([LIMITS[area], ""])
    lines.extend(
        [
            "|Skill|Demand|% usable|Required|Req % active|Preferred|Requested|Employers|ATS|Areas|Rec|Action|Largest %|Balanced %|Examples|",
            "|---|" + "---|" * 14,
        ]
    )
    for d in ranked[:top]:
        n = len(d.posts)
        kinds = Counter(p.evidence[d.skill].kind for p in d.posts)
        platforms = set().union(*(p.platforms for p in d.posts))
        cells = [
            d.skill,
            n,
            f"{100 * n / len(usable):.1f}",
            kinds["required"],
            f"{100 * kinds['required'] / len(subset):.1f}",
            kinds["preferred"],
            kinds["requested"],
            len(d.employers),
            len(platforms),
            len(d.areas),
            sum(p.recommended for p in d.posts),
            sum(p.actionable for p in d.posts),
            f"{100 * max(d.employers.values()) / n:.1f}",
            f"{100 * d.balanced:.2f}",
            " · ".join(map(ref, d.examples(1 if area else 2))),
        ]
        lines.append("|" + "|".join(map(str, cells)) + "|")
    return lines + [""]


def coverage(s: Snapshot) -> list[str]:
    usable = [p for p in s.posts if p.quality == "usable"]
    hit = sum(any(e.kind != "context" for e in p.evidence.values()) for p in usable)
    counts = Counter(p.quality for p in s.posts)
    contexts = sum(e.kind == "context" for p in usable for e in p.evidence.values())
    return [
        "# Technical skill demand",
        "",
        f"{s.stamp} · {VERSION} · {s.raw} active source records · {len(s.posts)} canonical posts · {len({p.employer for p in s.posts})} employers · {len({a for p in s.posts for a in p.platforms})} platforms.",
        "",
        f"Usable {len(usable)}. Missing {counts['missing']}, short {counts['short']}, possible truncation {counts['possible truncation']}. No detected demand in {len(usable) - hit} usable posts. Extraction coverage {hit}/{len(usable)} ({100 * hit / max(1, len(usable)):.1f}%). Detected {len(demand(s.posts))} requested concepts from {len(FAMILY)}. Context-only posting/skill pairs excluded {contexts}. Untagged posts {sum(not p.areas for p in s.posts)}.",
        "",
        "Demand counts each posting once per skill, taking required before preferred before requested (duties, alternatives or qualifications of unclear strength). Required % uses all active posts as the denominator. Demand % uses usable descriptions. Rec and Action count current recommendations and the narrower practical screen. Authorization may still be unknown.",
        "",
        "Areas overlap. Largest is the leading employer’s share of skill demand. Balanced averages within-employer demand rates equally across all employers with usable descriptions, including zeroes. Small boards can move this average. Frequency does not measure learning value.",
        "",
    ]


def distribution(ranked: list[Demand]) -> list[str]:
    lines = [
        "## Cross-category demand",
        "",
        "Counts by category for every detected demand concept. The same posting may account for several tags.",
        "",
        "|Skill|Areas|" + "|".join(AREAS) + "|",
        "|---|---|" + "---|" * len(AREAS),
    ]
    for d in sorted(ranked, key=lambda d: -len(d.areas)):
        tags = d.areas
        lines.append(
            f"|{d.skill}|{len(tags)}|" + "|".join(str(tags[a]) for a in AREAS) + "|"
        )
    lines.extend(
        [
            "",
            "## Employer concentration",
            "",
            "At least ten postings with half or more from one employer.",
            "",
        ]
    )
    for d in ranked:
        employer, n = d.employers.most_common(1)[0]
        if len(d.posts) >= 10 and n * 2 >= len(d.posts):
            lines.append(f"- {d.skill} — {employer}, {n}/{len(d.posts)}")
    return lines


def report(s: Snapshot) -> str:
    lines = coverage(s) + table(s.posts, 30)
    for a in AREAS:
        lines.extend(table(s.posts, 20, a))
    ranked = demand(s.posts)
    lines.extend(distribution(ranked))
    lines.extend(["", "## Full inventory", ""])
    lines.extend(table(s.posts, len(ranked))[2:])
    absent = sorted(set(FAMILY) - {d.skill for d in ranked})
    lines.append(
        "No qualifying demand observed for "
        + (", ".join(absent) or "none of the tracked concepts")
        + "."
    )
    lines.append(
        f"Single-line usable descriptions — {sum(p.quality == 'usable' and chr(10) not in (p.job.description or '') for p in s.posts)}."
    )
    lines.extend(
        [
            "",
            "## Extraction quality",
            "",
            "Descriptions below 180 characters or 25 words and apparent truncated endings are excluded. No match does not imply no requirement. Source text can be flattened or incomplete. Headers can spill across bullets. Alternative stacks, employer claims, credential subjects, nearby teams and ambiguous acronyms can produce errors. Proficiency, years and eligibility are not inferred. Confidence indicates wording specificity only. No labeled extraction benchmark is available.",
            "",
        ]
    )
    lines.extend(f"- {ref(p)} — {p.quality}" for p in s.posts if p.quality != "usable")
    return "\n".join(lines)


def explain(posts: list[Posting], skill: str, limit: int) -> str:
    hits = [p for p in posts if skill in p.evidence]
    lines = [
        f"{skill} · {FAMILY[skill]} · {VERSION} · {len(hits)} observations including context"
    ]
    for p in hits[:limit]:
        e = p.evidence[skill]
        lines.extend(
            [
                ref(p),
                f"{e.kind} ({e.confidence}) · {e.term} · {', '.join(sorted(p.areas))}",
                e.excerpt,
                "",
            ]
        )
    return "\n".join(lines)


def main(argv: Sequence[str]) -> int:
    from . import review

    if argv and argv[0] == "calibration-queue":
        from .calibration_queue import main as calibration_queue

        return calibration_queue(argv[1:])
    if argv and argv[0] in review.COMMANDS:
        return review.main(argv)
    parser = argparse.ArgumentParser(
        prog="python -m job_scout skills",
        epilog="Inventory commands: calibration-queue, " + ", ".join(review.COMMANDS),
    )
    cmds = parser.add_subparsers(dest="cmd", required=True)
    cmds.add_parser("report", help="Print full private Markdown report")
    for cmd in ("demand", "explain"):
        sub = cmds.add_parser(cmd)
        sub.add_argument("--top", type=int, default=20)
        sub.add_argument("--category", choices=AREAS)
        if cmd == "explain":
            sub.add_argument("skill")
    args = parser.parse_args(argv)
    if getattr(args, "top", 1) < 1:
        parser.error("--top must be positive")
    if args.cmd == "explain" and key(args.skill) not in INDEX:
        parser.error("Unknown taxonomy term")
    try:
        s = load()
        if args.cmd == "report":
            print(report(s))
        elif args.cmd == "demand":
            print("\n".join(coverage(s) + table(s.posts, args.top, args.category)))
        else:
            print(
                explain(
                    [
                        p
                        for p in s.posts
                        if not args.category or args.category in p.areas
                    ],
                    INDEX[key(args.skill)],
                    args.top,
                )
            )
    except (sqlite3.Error, OSError, ValueError) as exc:
        parser.error(str(exc))
    return 0
