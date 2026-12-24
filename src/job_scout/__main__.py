"""List configured public boards in configuration order."""

import argparse
import sys
import time
from dataclasses import replace
from pathlib import Path

import httpx

from job_scout.config import load_companies
from job_scout.daily import Settings
from job_scout.eligibility import Status
from job_scout.filtering import Decision, evaluate
from job_scout.models import JobPosting
from job_scout.preferences import Search, load_search
from job_scout.priority import local_policy, prioritize
from job_scout.profile import load_profile
from job_scout.providers import PROVIDERS
from job_scout.providers.common import failure
from job_scout.ranking import Fit, order, score
from job_scout.refinement import refined_fit
from job_scout.screening import access_for
from job_scout.technical import technical
from job_scout.views import Opportunity, select


def explain(decision: Decision) -> None:
    status = decision.eligibility.status
    action = (
        "FILTERED"
        if decision.exclusions
        else "REVIEW"
        if status == Status.UNKNOWN
        else "RETAINED"
    )
    print(f"   {action} | {status}")
    if not decision.categories:
        print("   Unclassified: insufficient role evidence")
    for category, reason in decision.categories.items():
        print(f"   {category} ({reason})")
    if not decision.eligibility.checks:
        print("   No eligibility checks configured.")
    for check in decision.eligibility.checks:
        print(f"   {check.rule}: {check.status} — {check.reason}")
    for note in decision.notes + decision.exclusions:
        print(f"   {note}")


def show_ranked(
    rows: list[tuple[JobPosting, Decision, Fit]],
    details: bool,
    opportunities: list[Opportunity] | None = None,
) -> None:
    """Group eligible, manual review and audit-only results across boards."""

    def key(row: tuple[JobPosting, Decision, Fit]) -> tuple[int, float, str, str, str]:
        job, decision, fit = row
        group = (
            2
            if decision.exclusions
            else int(decision.eligibility.status == Status.UNKNOWN)
        )
        return (group, *order(job, fit))

    display = (
        sorted(rows, key=key)
        if opportunities is None
        else [(r.job, r.decision, r.fit) for r in opportunities]
    )
    for i, (job, decision, fit) in enumerate(display, 1):
        print(
            f"{i}. {job.company} | {job.title} | {job.location or 'Unknown location'}"
        )
        print(f"   {job.url}")
        print(f"   {fit.summary()}")
        if opportunities is not None:
            priority = opportunities[i - 1].priority
            print(
                f"   Application priority: {priority.value if priority.value is not None else 'unscored'} | authorization: {priority.authorization.status}"
            )
            for name, signal in (
                ("Geography", priority.geo),
                ("Seniority", priority.level),
            ):
                print(
                    f"   {name}: {signal.state} (x{signal.factor:g}) — {signal.reason}"
                )
            row = opportunities[i - 1]
            if row.queue:
                print(f"   {row.queue} — {row.reason}")
                for check in priority.authorization.checks:
                    print(f"   {check.rule}: {check.reason}")
            print("   Search filters:")
        explain(decision)
        if details:
            print(f"   Scorer: {fit.version}")
            for name, component in fit.components.items():
                value = (
                    "unknown"
                    if component.score is None
                    else f"{component.score:.1f}/100"
                )
                print(
                    f"   {name}: {value} (+{fit.contributions.get(name, 0):.2f} points)"
                )
                for label, items in (
                    ("match", component.matches),
                    ("potential gap", component.gaps),
                    ("unverified", component.unknown),
                ):
                    if items:
                        print(f"     {label}: {', '.join(items)}")


def main(argv: list[str] | None = None) -> int:
    arguments = sys.argv[1:] if argv is None else argv
    if arguments and arguments[0] == "accessibility":
        from job_scout.accessibility import main as accessibility

        return accessibility(arguments[1:])
    if arguments and arguments[0] == "skills":
        from job_scout.skills.cli import main as skills

        return skills(arguments[1:])
    if arguments and arguments[0] == "market":
        from job_scout.expansion.market import main as market

        return market(arguments[1:])
    if arguments and arguments[0] == "expand":
        from job_scout.expansion.cli import main as expand

        return expand(arguments[1:])
    if arguments and arguments[0] == "eval":
        from job_scout.calibration.cli import main as calibration

        return calibration(arguments[1:])
    if arguments and arguments[0] in (
        "daily",
        "history",
        "track",
        "registry",
        "second-look",
    ):
        from job_scout.daily import main as pilot

        return pilot(arguments)
    parser = argparse.ArgumentParser(
        description="List public job boards.",
        epilog="Local commands: daily, history, track, registry, eval, expand, skills, accessibility, second-look. Use COMMAND --help for options.",
    )
    if arguments and arguments[0] == "sheets":
        parser.error(
            "Unsupported command 'sheets'. The Google Sheets CLI has been retired."
        )
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument(
        "--search", type=Path, help="Private TOML search and eligibility rules"
    )
    parser.add_argument(
        "--all", action="store_true", help="Also show excluded jobs and their reasons"
    )
    parser.add_argument(
        "--profile", type=Path, help="Rank using a candidate TOML profile"
    )
    parser.add_argument("--details", action="store_true", help="Show score breakdown")
    parser.add_argument(
        "--borderline", action="store_true", help="Review unclassified technical roles"
    )
    parser.add_argument(
        "--view",
        choices=(
            "technical",
            "application",
            "unsuitable",
            "audit",
            "priority",
            "review",
        ),
        help="Priority and review use fit-v3",
    )
    parser.add_argument(
        "--priority", type=Path, help="Optional application policy TOML"
    )
    parser.add_argument(
        "--v3", action="store_true", help="Use fit-v3 for technical or audit view"
    )
    args = parser.parse_args(argv)
    if args.v3 and args.view not in ("technical", "audit", "priority", "review"):
        parser.error("--v3 requires technical, audit, priority or review view")
    revised = args.v3 or args.view in ("priority", "review")
    if args.view and not args.profile:
        parser.error("--view requires --profile")
    if args.priority and not args.view:
        parser.error("--priority requires --view")
    if args.all and args.view in ("application", "unsuitable", "priority", "review"):
        parser.error("Use --view audit to inspect all postings")
    if args.details and not args.profile:
        parser.error("--details requires --profile")
    if args.borderline and not args.search:
        parser.error("--borderline requires --search with target categories")
    try:
        policy = local_policy(args.priority, args.profile)
        companies = load_companies(args.config)
        search = load_search(args.search) if args.search else None
        if args.borderline and (not search or not search.categories):
            parser.error("--borderline requires target categories")
        profile = load_profile(args.profile) if args.profile else None
        if profile:
            search = profile.search(search or Search())
        settings = (
            Settings(
                profile, search, policy, "interactive", access=access_for(args.profile)
            )
            if revised and search and profile
            else None
        )
    except ValueError as error:
        parser.error(str(error))
    opportunities: list[Opportunity] = []
    ranked: list[tuple[JobPosting, Decision, Fit]] = []
    if profile:
        print(
            "Technical fit is a relevance heuristic. Coverage is the share of assessed weight."
        )
    incomplete = total = retained = review = 0
    if search:
        print(
            "Configured checks only. Review evidence manually. No legal determination."
        )
    with httpx.Client() as client:
        for position, company in enumerate(companies):
            if position:
                time.sleep(1)
            label = f"{company.name} ({company.provider})"
            print(label)
            try:
                result = PROVIDERS[company.provider](company, client)
            except Exception as exc:  # noqa: BLE001 - isolate each external adapter
                result = failure(f"Unexpected provider failure ({type(exc).__name__}).")
            for index, job in enumerate(result.jobs, 1):
                decision = (
                    evaluate(job, search, borderline=args.borderline, actionable=True)
                    if search
                    else None
                )
                fit = (
                    score(job, decision.categories, profile)
                    if decision and profile and not args.view
                    else None
                )
                if args.view and profile and search:
                    fit = (refined_fit if revised else technical)(job, profile, search)
                if (
                    decision
                    and profile
                    and fit
                    and fit.score is not None
                    and fit.score < profile.minimum_score
                ):
                    decision = replace(
                        decision,
                        exclusions=decision.exclusions
                        + ("below minimum technical score",),
                    )
                screened = (
                    settings.screen(job, decision, fit)
                    if settings and decision and fit
                    else None
                )
                if screened:
                    decision = screened.decision
                if decision and decision.exclusions:
                    if not args.all and not args.view:
                        continue
                else:
                    retained += 1
                    if decision and decision.eligibility.status == Status.UNKNOWN:
                        review += 1
                if decision and fit:
                    if args.view and search and profile:
                        opportunities.append(
                            screened
                            if screened
                            else Opportunity(
                                job,
                                decision,
                                fit,
                                prioritize(
                                    job, fit, profile, search.constraints, policy
                                ),
                            )
                        )
                    else:
                        ranked.append((job, decision, fit))
                    continue
                print(f"{index}. {job.title} | {job.location or 'Unknown location'}")
                print(f"   {job.url}")
                if decision:
                    explain(decision)
            for message in result.errors:
                print(f"{label}: {message}", file=sys.stderr)
            print(
                f"{company.provider} | {result.status} | received {result.received_count} | valid {len(result.jobs)} | invalid {result.invalid_count}"
            )
            total += len(result.jobs)
            incomplete += result.status != "complete"
    selected = select(opportunities, args.view, policy) if args.view else None
    show_ranked(ranked, args.details, selected)
    if selected is not None:
        print(f"View {args.view} | shown {len(selected)} of {total}")
    print(f"Boards {len(companies)} | incomplete {incomplete} | postings {total}")
    if search:
        print(
            f"Retrieved {total} | retained {retained} | filtered out {total - retained} | eligibility review {review}"
        )
    return int(incomplete > 0)


if __name__ == "__main__":
    raise SystemExit(main())
