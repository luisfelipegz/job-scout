"""Private Markdown companion to the complete machine-readable diagnostics."""

from typing import Any


def markdown(result: dict[str, Any]) -> str:
    metrics = result["metrics"]
    rows = result["rows"]
    lines = [
        "# Reviewed top 30 · v1",
        f"Freshness evaluated at {result['as_of']}.",
        "30 verified IDs and human ratings. Grades 0/1/2/3 have counts 0/4/14/12. Mean 2.2667. Keep fit-v3. These selected leads are diagnostic only. One job changes P@10 by ten percentage points. No global recall or independent validation.",
        "## Ranking",
        "Grade 3 precision. Exponential gain. Ties use smaller ID first and average ranks for correlation. Review is mixed queue order. Priority is compared with technical grades only.",
        "",
        "|Order|N|P5|P10|nDCG5|10|30|Weak 5/10/20|Spearman|",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for name, m in metrics.items():
        values = [m[k] for k in ("n", "p5", "p10", "ndcg5", "ndcg10", "ndcg30")]
        values.extend(["/".join(str(m[f"weak{k}"]) for k in (5, 10, 20)), m["rho"]])
        lines.append(
            "|"
            + name
            + "|"
            + "|".join(
                str(round(v, 4)) if isinstance(v, float) else str(v) for v in values
            )
            + "|"
        )
    for name, m in metrics.items():
        if name == "review":
            continue
        lines.extend(["", f"### {name}", "Grade · count · mean · median"])
        for grade, stats in m["by_grade"].items():
            lines.append(
                f"- {grade} · {stats['n']} · {stats['mean']} · {stats['median']}"
            )
        lines.append(
            "Overlapping discovery tags · relevant / total · relevant in top ten · strong in top ten"
        )
        for area, c in m["coverage"].items():
            lines.append(
                f"- {area} · {c['relevant']}/{c['n']} · {c['top10_relevant']} · {c['top10_strong']}"
            )
    for name, m in metrics.items():
        if name[0] not in ("B", "C"):
            continue
        base = "A" + name[1:]
        lines.extend(["", f"### {name} versus {base}"])
        for direction in ("improved", "declined", "stable", "unavailable"):
            ids = []
            for row in rows:
                if row["user_rating"] != 3:
                    continue
                a, b = row["ranks"][base], row["ranks"][name]
                change = (
                    "unavailable"
                    if None in (a, b)
                    else "improved"
                    if b < a
                    else "declined"
                    if b > a
                    else "stable"
                )
                if change == direction:
                    ids.append(f"#{row['job_id']} ({a} → {b})")
            lines.append(f"- Strong ranks {direction} — " + (", ".join(ids) or "none"))
        for key in ("top10_relevant", "top10_strong"):
            losses = []
            for area, counts in m["coverage"].items():
                prior = metrics[base]["coverage"][area][key]
                if counts[key] < prior:
                    losses.append(f"{area} {prior} → {counts[key]}")
            lines.append(f"- {key} losses — " + (", ".join(losses) or "none"))
    for grade, heading in [(1, "Highest weak matches"), (3, "Lowest strong matches")]:
        ordered = sorted(
            (
                r
                for r in rows
                if r["user_rating"] == grade and r["fit"]["score"] is not None
            ),
            key=lambda r: r["fit"]["score"],
            reverse=grade == 1,
        )
        lines.extend(
            [
                "",
                f"## {heading}",
                ", ".join(f"#{r['job_id']} ({r['fit']['score']})" for r in ordered),
            ]
        )
    lines.extend(
        [
            "",
            "## Evidence and movement",
            "A is production. B discounts unverified specialist requirements. C also tests transfer. These phrase rules can miss alternatives and double-count skills. Check independently before promotion. Compare ranks in the JSON for every job.",
            "Priority multiplies technical points by stage, geography, authorization and critical-gap factors. Age affects daily ordering separately. Excerpts are literal fragments. Profile terms are self-reported. Components, partial matches and gaps are model interpretations. Missing evidence stays unknown.",
        ]
    )
    for r in rows:
        p = r["priority"]
        lines.extend(
            [
                "",
                f"### #{r['job_id']} {r['employer']} — {r['title']} · grade {r['user_rating']}",
                f"Review {r['review_rank']} · snapshot {r['snapshot_technical_fit']} / {r['snapshot_application_priority']} · {r['queue']} · {r['reason']}",
            ]
        )
        for name, s in r["scores"].items():
            lines.append(
                f"- {name} technical {s['technical']} (rank {r['ranks'][name + ' technical']}) / priority {s['priority']} (rank {r['ranks'][name + ' priority']}) — {s['reason']}"
            )
        for f in ("level", "geo"):
            lines.append(f"- {f} ×{p[f]['factor']} — {p[f]['reason']}")
        lines.extend(
            [
                f"- Authorization {r['authorization']} ×{r['authorization_factor']} · critical ×{r['critical_factor']} · prior application {r['application_flag']} · duplicate link {r['duplicate_link']}",
                f"- {r['freshness']['detail']} · verify age {r['verify_age']}",
                f"- Profile evidence — {', '.join(r['profile_evidence']) or 'unknown'}",
                f"- Posting — {r['description']}",
            ]
        )
        for kind, quotes in r["posting_excerpts"].items():
            if quotes:
                lines.append(f"  - {kind} — …{quotes[0]}…")
        for field, c in r["fit"]["components"].items():
            lines.append(
                f"- {field} +{r['fit']['contributions'].get(field, 0):.2f} · "
                + " · ".join(k + " " + (", ".join(v) or "—") for k, v in c.items())
            )
    return "\n".join(lines) + "\n"
