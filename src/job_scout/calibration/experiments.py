"""Small counterfactuals on stored text. Never inspect grades, identity or rank."""

import re
from dataclasses import replace

from job_scout.daily import Settings
from job_scout.profile import Profile
from job_scout.refinement import refine
from job_scout.views import Opportunity

# Require both a qualification and corroborating work context.
SPECIALISTS = (
    (
        "molecular simulation",
        r"(?:hands-on|demonstrated) (?:expertise|experience) in molecular (?:simulation|dynamics)",
        r"free energy methods|enhanced sampling",
    ),
    (
        "guidance, navigation, and control",
        r"experience (?:working with|developing) guidance,? navigation,? and control systems",
        r"flight software|6-dof simulations",
    ),
    (
        "python interop",
        r"(?:have built|experience building) python interop(?:erability)? layers in production",
        r"abi contracts|c-abi bridging",
    ),
    (
        "quantum algorithms",
        r"(?:must have|required:) (?:experience|expertise) in quantum algorithms",
        r"fault.tolerant|quantum circuits",
    ),
    (
        "compiler engineering",
        r"must have (?:experience|expertise) (?:building|developing) compilers",
        r"llvm|code generation",
    ),
    (
        "low-latency systems",
        r"must have experience building low-latency systems",
        r"kernel bypass|network drivers",
    ),
    (
        "production ml",
        r"must have experience deploying models in production",
        r"on-call|model serving",
    ),
    (
        "production software",
        r"experience developing production software",
        r"accountable for their reliability|on-call",
    ),
)


def discount(body: str, profile: Profile) -> tuple[float, str]:
    known = set(profile.experience) | set(profile.skills) | set(profile.qualifications)
    for name, pattern, context in SPECIALISTS:
        match = re.search(pattern, body, re.IGNORECASE)
        support = re.search(context, body, re.IGNORECASE)
        if name in known or not match or not support:
            continue
        prefix = re.split(
            r"[.!?\n]| - | (?=At least |\d+\+ years )", body[: match.start()]
        )[-1][-90:]
        suffix = body[match.end() :].split(".")[0][:55]
        if re.search(
            r"\b(no|not|optional|preferred|bonus|plus|or|nice to have)\b",
            prefix,
            re.IGNORECASE,
        ) or re.search(
            r"^\s*,?\s*(?:or\b|is not|is preferred|preferred|optional)|not required|a plus",
            suffix,
            re.IGNORECASE,
        ):
            continue
        factor = 0.90 if name == "production software" else 0.75
        return (
            factor,
            f"Unverified {name} ×{factor} — {match.group()} / {support.group()}",
        )
    return 1.0, "No supported specialist adjustment"


def transfer(body: str, profile: Profile) -> str:
    experience = set(profile.experience)
    if (
        {"semiconductor characterization", "scientific instrumentation"} <= experience
        and re.search(
            r"perform electrical characterization|test semiconductor devices",
            body,
            re.IGNORECASE,
        )
        and re.search(
            r"probe stations|wafer probing|build custom measurement test benches",
            body,
            re.IGNORECASE,
        )
    ):
        return "Characterization and instrumentation support device measurement tasks"
    if (
        "phd" in profile.qualifications
        and {"physics", "hypothesis testing", "data analysis"} <= experience
        and re.search(
            r"ph\.?d\.?[^.!?]{0,110}\b(?:physics|stem)\b", body, re.IGNORECASE
        )
        and re.search(r"analyzing market data|statistical methods", body, re.IGNORECASE)
        and re.search(
            r"calibrating [^.!?]{0,60}simulators|build predictive models",
            body,
            re.IGNORECASE,
        )
        and any(
            lang in profile.skills and lang in body.lower()
            for lang in ("python", "c++")
        )
    ):
        return "Accepted science doctorate with programming, empirical analysis and model building"
    return ""


def trial(
    row: Opportunity, settings: Settings, variant: str
) -> tuple[Opportunity, str]:
    body = row.job.description or ""
    score = row.fit.score
    if variant not in ("B", "C"):
        raise ValueError("Unknown experiment")
    if score is None or not body.strip():
        return row, "Description or score unavailable"
    if any(g.startswith("critical:") for g in row.fit.components["experience"].unknown):
        return row, "Existing critical gap retained"
    factor, reason = discount(body, settings.profile)
    value = score * factor
    if variant == "C" and factor == 1:
        credit = transfer(body, settings.profile)
        if credit:
            value += 0.25 * (100 - score)
            reason = credit + " (+25% of remaining points)"
    if value == score:
        return row, reason
    fit = replace(row.fit, score=round(value, 2), version=f"trial-{variant}")
    return refine(
        row.job, row.decision, fit, settings.profile, settings.search, settings.policy
    ), reason
