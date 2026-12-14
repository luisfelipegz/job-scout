"""Fit-v3 evidence rules and two application queues. No reference labels."""

import re
from dataclasses import replace

from job_scout.appointments import VERIFY
from job_scout.classification import match
from job_scout.eligibility import Assessment, Check, Status
from job_scout.filtering import Decision
from job_scout.models import JobPosting
from job_scout.preferences import Search
from job_scout.priority import Policy, Signal, prioritize, seniority
from job_scout.profile import Profile
from job_scout.ranking import Fit
from job_scout.recruitment import recruitment, senior_scope
from job_scout.technical import technical
from job_scout.views import Opportunity

# Each group contains equivalent evidence, never a general parent discipline.
SPECIALISTS = (
    ("computational chemistry", "quantum chemistry"),
    (
        "continuum domain",
        "continuum mechanics",
        "continuum physics",
        "computational fluid dynamics",
    ),
    (
        "electronic structure theory",
        "electronic structure methods",
        "density functional theory",
        "dft",
    ),
    ("molecular dynamics", "atomistic md", "coarse-grained md"),
    ("soft matter physics", "soft matter simulation"),
    ("cheminformatics", "small molecule drug discovery", "small molecule datasets"),
    (
        "hardware fundamentals",
        "hardware design",
        "fpga",
        "asic design",
        "systemverilog",
        "vhdl",
    ),
    (
        "photonic design",
        "photonics design",
        "design of photonic devices",
        "photonic device design",
        "designing photonic devices",
        "integrated photonics design",
    ),
    (
        "electronic device design",
        "design of electronic devices",
        "semiconductor device design",
        "analog circuit design",
        "circuit design",
        "power electronics design",
    ),
    (
        "production software engineering",
        "production software development",
        "production systems",
        "production software",
        "production-grade software",
    ),
    ("gpu programming", "cuda programming"),
    ("thin film synthesis", "thin film deposition"),
    ("quantum error correction", "quantum error correcting codes"),
)
_OPTIONAL = re.compile(
    r"\b(?:preferred|nice to have|bonus|optional|not required|a plus|no prior|not necessary|not essential|no experience)\b"
)
_DEMAND = re.compile(
    r"\b(?:required|requirements|must have|must demonstrate|expertise in|proficien(?:cy in|t in)|deep understanding of|strong background in|hands.on experience|experience (?:in|with|building|developing)|knowledge of|track record of|specialist in|you will (?:design|build|implement|develop))\b"
)


def critical_gaps(job: JobPosting, profile: Profile) -> tuple[str, ...]:
    known = " ; ".join((*profile.skills, *profile.experience, *profile.qualifications))
    text = re.sub(r"[-–— ]+", " ", (job.description or "").lower())
    clauses = re.split(r"[.;!?\n•]", text)
    gaps = []
    for group in SPECIALISTS:
        if match(known, group):
            continue
        for clause in clauses:
            term = match(clause, group)
            if not term:
                continue
            term = term.replace("-", " ")
            start = clause.find(term)
            before = clause[max(0, start - 88) : start]
            after = clause[start + len(term) : start + len(term) + 45]
            if (
                _OPTIONAL.search(before + " " + after)
                or re.search(
                    r"such as|for example|interest in|willingness to learn",
                    before[-35:],
                )
                or re.search(r"\bor\b", before[-24:] + " " + after[:24])
            ):
                continue
            if _DEMAND.search(before) or re.match(
                r"(?: experience| expertise| skills)? (?:is )?(?:required|mandatory|essential)\b",
                after,
            ):
                evidence = (before + term + after).strip()
                gaps.append(f"{term} unverified — “{evidence}”")
                break
    return tuple(gaps)


def refined_fit(job: JobPosting, profile: Profile, search: Search) -> Fit:
    """Apply one bounded discount across components, regardless of gap count."""
    fit = technical(job, profile, search)
    gaps = critical_gaps(job, profile)
    if not gaps:
        return replace(fit, version="fit-v3")
    parts = fit.components.copy()
    exp = parts["experience"]
    parts["experience"] = replace(
        exp, unknown=exp.unknown + tuple("critical: " + g for g in gaps)
    )
    points = {k: v * 0.6 for k, v in fit.contributions.items()}
    return Fit(
        None if fit.score is None else round(sum(points.values()), 2),
        fit.coverage,
        parts,
        points,
        "fit-v3",
    )


def career_stage(job: JobPosting, profile: Profile, policy: Policy) -> Signal:
    """Inspect explicit commercial constraints before accepting degree pathways."""
    if senior_scope(job):
        return Signal(
            "no",
            policy.excessive,
            "Advanced research agenda ownership and mentoring responsibilities",
        )
    text = re.sub(r"ph\.d\.?", "phd", (job.description or "").lower())
    # A disjunction permits academic work, but does not prove the number of years.
    text = re.sub(
        r"\b(?:(?:industry|professional) or (?:academic|research)|(?:academic|research) or (?:industry|professional))\b",
        "research",
        text,
    )
    text = re.sub(
        r"\b(?:industry|professional) (?:experience )?or equivalent (?:academic|research) experience",
        "research experience",
        text,
    )
    text = re.sub(
        r"\b(?:industry|professional) experience or (?:a )?phd\b",
        "experience or a phd",
        text,
    )
    base = seniority(replace(job, description=text), profile, policy)
    phd = "phd" in profile.qualifications
    academic = False
    uncertain = False
    for part in re.split(r"[.;!?\n•]", text):
        if not part.strip():
            continue
        for hit in re.finditer(r"\b(\d{1,2})(?:[-–]\d+)?\+? (?:years?|yrs?)\b", part):
            n = int(hit[1])
            tail = part[hit.end() : hit.end() + 100]
            prefix = part[max(0, hit.start() - 28) : hit.start()]
            if (
                n == 0
                or re.match(r" (?:ago|track record and|in business)", tail)
                or _OPTIONAL.search(prefix[-14:] + " " + tail[:45])
            ):
                continue
            if phd and re.search(
                r"^.{0,30}experience,? or (?:a )?phd\b(?! with| plus)", tail
            ):
                academic = True
                continue
            if not re.search(
                r"experience|industry|post[- ]?(?:phd|degree)|research|trading|leadership|manag|engineering",
                tail,
            ):
                continue
            if (
                re.search(
                    r"\b(?:commercial|industry|professional|post[- ]?(?:phd|degree))\b",
                    tail[:66],
                )
                and n < policy.industry_threshold
                and not re.search(r"post[- ]|commercial|professional", tail[:66])
            ):
                uncertain = True
                continue
            if re.search(
                r"\b(?:commercial|industry|professional|post[- ]?(?:degree|phd|doctoral)|after (?:the |your )?phd|in production|production trading)\b",
                tail[:66],
            ) or re.search(r"(?:phd (?:plus|with|\+)|post[- ]phd)\s*$", prefix):
                return Signal(
                    "no",
                    policy.excessive,
                    f"Explicit professional or post-degree requirement: {hit.group()}{tail[:65]}",
                )
            if n >= policy.advanced_threshold and re.search(
                r"experience as (?:an? )?|experience (?:developing|engineering|delivering|managing|leading)|engineering experience",
                tail,
            ):
                return Signal(
                    "no",
                    policy.excessive,
                    f"Advanced role experience: {hit.group()}{tail[:65]}",
                )
            if (
                "research" in tail
                and policy.research_years is not None
                and n <= policy.research_years
            ):
                academic = True
            else:
                uncertain = True
        for hit in re.finditer(
            r"\b(?:proven |demonstrated )?track record (?:of|in) [^,]{0,55}(?:profitable|live trading|commercial research|production trading|generating alpha)|\b(?:manage|supervise|lead and mentor|hire and develop) (?:a |the |our )?(?:team|direct reports|engineers|scientists)|\b(?:own|set|drive) (?:the )?(?:technical strategy|engineering roadmap)|\b(?:people management|technical leadership) (?:experience )?(?:required|essential)",
            part,
        ):
            context = part[max(0, hit.start() - 30) : hit.end() + 25]
            if not _OPTIONAL.search(context) and not re.search(
                r"will not|no need to|not expected", context
            ):
                return Signal(
                    "no",
                    policy.excessive,
                    "Leadership or professional track record: " + hit.group(),
                )
        if phd and re.search(
            r"equivalent (?:industry or )?(?:academic|research)|academic or industry research|(?:doctoral|phd) research (?:counts|qualifies|accepted)",
            part,
        ):
            academic = True
    if base.state == "no" or "graduation window" in base.reason:
        return base
    if uncertain:
        return Signal(
            "review",
            policy.unclear_seniority,
            "Confirm qualifying years and whether doctoral work counts",
        )
    if academic:
        return Signal("yes", 1, "Doctoral or equivalent research pathway")
    if re.search(
        r"\b(?:senior|staff|principal|manager|director|lead)\b",
        job.title,
        re.IGNORECASE,
    ):
        return base
    if (
        phd
        and re.search(
            r"research scientist|applied scientist|quantitative researcher|research engineer",
            job.title,
            re.IGNORECASE,
        )
        and re.search(
            r"\b(?:independent research|research experience|research background|research lab|strong publication record)\b",
            text,
        )
    ):
        return Signal("yes", 1, "Research credentials aligned with stated pathway")
    return base


def authorization(job: JobPosting, original: Assessment, search: Search) -> Assessment:
    if original.status == Status.INELIGIBLE:
        return original
    checks = list(original.checks)
    if re.search(
        r"\b(?:sponsorship\s*:\s*yes|we sponsor (?:work )?visas)\b",
        job.description or "",
        re.IGNORECASE,
    ):
        checks.append(
            Check(
                "sponsorship statement",
                Status.UNKNOWN,
                "Employer advertises sponsorship; individual coverage unverified",
            )
        )
    if search.constraints.has_work_authorization is None:
        checks.append(
            Check(
                "individual authorization",
                Status.UNKNOWN,
                "Individual authorization unverified",
            )
        )
    return Assessment(tuple(checks))


def refine(
    job: JobPosting,
    decision: Decision,
    fit: Fit,
    profile: Profile,
    search: Search,
    policy: Policy,
) -> Opportunity:
    original = prioritize(job, fit, profile, search.constraints, policy)
    level = career_stage(job, profile, policy)
    cohort = recruitment(job, policy, search.exclude_student_only)
    if cohort and (cohort.state == "no" or level.state != "no"):
        level = cohort
    auth = authorization(job, original.authorization, search)
    gaps = [
        g for g in fit.components["experience"].unknown if g.startswith("critical:")
    ]
    factor = {
        Status.INELIGIBLE: policy.ineligible,
        Status.UNKNOWN: policy.unknown_authorization,
        Status.ELIGIBLE: 1.0,
    }[auth.status]
    value = (
        None
        if fit.score is None
        else round(
            fit.score
            * level.factor
            * original.geo.factor
            * factor
            * (0.25 if gaps else 1),
            2,
        )
    )
    priority = replace(original, level=level, authorization=auth, value=value)
    queue = "audit"
    reason = "Below relevance threshold or unscored"
    if gaps:
        reason = (
            "Critical specialization unverified (technical ×0.60, priority ×0.25): "
            + " | ".join(gaps)
        )
    elif decision.exclusions:
        reason = ", ".join(decision.exclusions)
    elif (
        level.state == "no"
        or original.geo.state == "no"
        or auth.status == Status.INELIGIBLE
    ):
        reason = "Practical constraint failed"
    elif fit.score is not None and fit.score >= policy.relevant_score:
        if (
            level.state == "yes"
            and original.geo.state == "yes"
            and fit.score >= policy.strong_score
            and fit.coverage >= 0.65
            and not priority.unsuitable(policy)
        ):
            queue = "priority"
            reason = (
                "Strong technical evidence and positive location and career signals"
            )
        else:
            queue = "review"
            pending = []
            if level.state != "yes":
                pending.append(level.reason)
            if original.geo.state != "yes":
                pending.append(original.geo.reason)
            if fit.score < policy.strong_score:
                pending.append(f"Technical score below {policy.strong_score:g}")
            if fit.coverage < 0.65:
                pending.append("Evidence coverage below 65%")
            if priority.unsuitable(policy):
                pending.append("Below minimum application priority")
            reason = " | ".join(pending)
    for note in decision.notes:
        if note.startswith(VERIFY) and queue != "audit":
            reason = note if queue == "priority" else f"{note} | {reason}"
            queue = "review"
    return Opportunity(job, decision, fit, priority, queue, reason)
