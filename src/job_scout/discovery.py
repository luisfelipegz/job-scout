"""Daily discovery evidence, independent of the historical fit classifiers."""

import re
from dataclasses import replace

from job_scout.filtering import Decision
from job_scout.models import JobPosting

# A role phrase in a title or a concrete responsibility in the description.
AREAS = {
    "quantitative": r"quant(?:itative)? (?:trader|trading|research\w*|developer|analyst)|systematic (?:\w+ ){0,2}(?:trader|trading|strategies|research)|algorithmic trading|alpha research|pricing models",
    "statistics": r"data (?:scien\w+|analyst)|statistician|biostatistics|statistical (?:analysis|inference|model\w*)|causal inference|experimental design",
    "ml": r"machine learning|deep learning|neural networks?|reinforcement learning|(?:ai|ml) (?:research\w*|engineer\w*|models?)|language models?|computer vision",
    "research": r"research (?:scientist|fellow|associate|engineer|software|and development)|r&d|applied scientist|postdoc(?:toral)?|materials scien\w*|characterization scientist",
    "physics": r"physicist|physics|quantum|photonics?|optical (?:scientist|engineer|systems?)|condensed matter|solid[- ]state materials|laser engineer|accelerator science",
    "instrumentation": r"semiconductors?|instrumentation|(?:materials|device|silicon|electrical) characterization|microfabrication|metrology|mems|wafer|silicon (?:systems|validation)|detector development",
    "modeling": r"model(?:l)?ing|simulations?|numerical (?:methods|analysis|optimization)|optimization|monte carlo|finite element|computational (?:materials|physics|chemistry|fluid dynamics)|cae engineer",
    "scientific_software": r"scientific (?:software|computing|programming)|computational (?:science|research|scientist)|research engineer\w*|research software|software engineer,? research|high[- ]performance computing|hpc",
}
PATTERNS = {k: re.compile(rf"\b(?:{v})\b", re.IGNORECASE) for k, v in AREAS.items()}
NON_ROLE = re.compile(
    r"\b(sales|recruit\w*|marketing|account executive|product manager|counsel|finance operations|human resources|business development|talent|safety officer)\b",
    re.IGNORECASE,
)
TECHNICAL = re.compile(
    r"\b(engineer\w*|scientist|research\w*|developer|analyst|physicist|statistician|postdoc\w*|trader|quant|fellow|modeler|mathematician)\b",
    re.IGNORECASE,
)
TASK = re.compile(
    r"\b(?:build|develop|design|implement|perform|conduct|evaluate|optimize|train|validate|run|create|analy[sz]e)(?:s|ing)?\b[^.!?;–-]{0,45}$",
    re.IGNORECASE,
)


def tags(job: JobPosting) -> dict[str, str]:
    evidence = {}
    body = job.description or ""
    for key, pattern in PATTERNS.items():
        if match := pattern.search(job.title):
            evidence[key] = "title: " + match[0]
        elif TECHNICAL.search(job.title):
            for match in pattern.finditer(body):
                before = body[max(0, match.start() - 70) : match.start()]
                task = TASK.search(before)
                if not task or re.search(
                    r"\b(?:we|company|backgrounds? in|experience in|our mission is to)\s+$",
                    before[: task.start()],
                    re.IGNORECASE,
                ):
                    continue
                if not re.search(
                    r"\b(?:training,|our company|test in|to build quantum|experience in|partner with|design verification,)",
                    task[0],
                    re.IGNORECASE,
                ):
                    evidence[key] = "task: " + task[0] + match[0]
                    break
    return evidence


def broaden(
    job: JobPosting, decision: Decision, evidence: dict[str, str] | None = None
) -> Decision:
    if evidence is None:
        evidence = tags(job)
    exclusions = decision.exclusions
    if (
        evidence
        and not NON_ROLE.search(job.title)
        and (
            TECHNICAL.search(job.title)
            or re.search(
                r"\b(computational|quantitative|simulation|modeling)\b",
                job.title,
                re.IGNORECASE,
            )
        )
    ):
        exclusions = tuple(e for e in exclusions if e != "no target category matched")
    return replace(
        decision,
        exclusions=exclusions,
        notes=decision.notes
        + tuple(f"Discovery {key} — {value}" for key, value in evidence.items()),
    )
