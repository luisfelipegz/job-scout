"""Multi-label title and corroborated description rules."""

import re

from job_scout.models import JobPosting
from job_scout.preferences import Search

# Each category has title phrases, description topics and hands-on evidence.
RULES = {
    "quantitative_research": (
        (
            "quantitative researcher",
            "quantitative research",
            "quant researcher",
            "quant research",
            "quantitative analyst",
            "quant analyst",
            "quantitative strategist",
        ),
        (
            "quantitative research",
            "systematic trading",
            "quantitative trading",
            "trading strategies",
        ),
        (
            "backtesting",
            "backtest",
            "alpha signals",
            "statistical models",
            "signal generation",
        ),
    ),
    "machine_learning": (
        (
            "machine learning",
            "ml engineer",
            "ml research",
            "ai research",
            "ml scientist",
            "ml researcher",
            "ai engineer",
            "ai researcher",
            "ai scientist",
            "artificial intelligence",
            "deep learning",
            "computer vision",
            "applied scientist",
            "generative ai",
            "research scientist ai",
        ),
        (
            "machine learning",
            "deep learning",
            "neural networks",
            "large language models",
            "computer vision",
        ),
        (
            "pytorch",
            "tensorflow",
            "model training",
            "model evaluation",
        ),
    ),
    "data_science": (
        ("data scientist", "data science", "decision scientist"),
        (
            "data science",
            "predictive modeling",
            "statistical analysis",
            "causal inference",
        ),
        (
            "a/b testing",
            "experimentation",
            "statistical modeling",
            "predictive models",
            "hypothesis testing",
            "build models",
        ),
    ),
    "research_engineering": (
        (
            "research engineer",
            "research engineering",
            "scientific computing",
            "scientific software",
            "computational scientist",
            "numerical software",
            "high performance computing",
            "hpc engineer",
            "software engineer hpc",
        ),
        (
            "scientific computing",
            "numerical simulation",
            "high performance computing",
            "research engineering",
            "scientific software",
        ),
        (
            "numerical methods",
            "simulation software",
            "parallel computing",
            "mpi",
            "solvers",
            "cuda",
            "numerical algorithms",
        ),
    ),
}


def match(value: str, phrases: tuple[str, ...]) -> str | None:
    """Literal phrase matching with word boundaries and flexible separators."""
    normalized = re.sub(r"[-–—\s]+", " ", value.lower())
    for phrase in phrases:
        term = re.sub(r"[-–—\s]+", " ", phrase.lower())
        if re.search(r"(?<!\w)" + re.escape(term) + r"(?!\w)", normalized):
            return phrase
    return None


# Require an action and its technical object in the same local context.
# Do not join company boilerplate to an unrelated skills list.
_ML_TASK = re.compile(
    r"\b(?:train(?:ing)?|fine[ -]?tun(?:e|ing)|deploy(?:ing)?|build(?:ing)?|"
    r"develop(?:ing)?|evaluat(?:e|ing)|validat(?:e|ing)|optimiz(?:e|ing))\b"
    r"(?: (?:our|the|a|new|novel|production|scalable|distributed|advanced|custom|large-scale|state-of-the-art)){0,3} +(?:"
    r"(?:algorithms (?:and|or) )?"
    r"(?:machine learning|ml|deep learning|computer vision|ai|predictive|foundation|language) (?:models?|systems?|pipelines?)|"
    r"neural networks?|llms?|large language models?)(?! output)\b",
    re.IGNORECASE,
)
_ML_ENGINEERING = re.compile(
    r"\b(?:build|develop|implement|design|train|optimize|scale|deploy|improve|evaluate|validate|drive|own|lead|feed)\b",
    re.IGNORECASE,
)


def _ml_evidence(
    body: str, topics: tuple[str, ...], signals: tuple[str, ...]
) -> str | None:
    for sentence in re.split(r"[.!?;\n]", body):
        if re.search(
            r"\b(?:bonus qualifications|nice to have|preferred qualifications|familiarity with|experience with|collaborate with|partner with|no experience|not required)\b",
            sentence,
            re.IGNORECASE,
        ):
            continue
        task = _ML_TASK.search(sentence)
        if task and re.search(
            r"\b(?:from .{0,55} to|tools? (?:for|that)|teams? (?:that|who)|do not|will not) $",
            sentence[: task.start()],
            re.IGNORECASE,
        ):
            continue
        if task:
            return task.group()
        for action in _ML_ENGINEERING.finditer(sentence):
            context = sentence[action.start() : action.start() + 155]
            topic = match(context, topics + ("ml",))
            method = match(context, signals)
            if method and (topic or method == "model training"):
                return " + ".join(
                    part for part in (action.group(), topic, method) if part
                )
    return None


def classify(job: JobPosting, search: Search) -> dict[str, str]:
    reasons: dict[str, str] = {}
    # Product names and team labels in nontechnical titles are weak evidence.
    if not match(
        job.title,
        (
            "data scientist",
            "research engineer",
            "machine learning engineer",
            "quantitative researcher",
        ),
    ) and match(
        job.title,
        (
            "sales",
            "recruiter",
            "account executive",
            "marketing",
            "recruiting",
            "product manager",
            "program manager",
            "program management",
            "business development",
            "account manager",
            "legal counsel",
            "customer success",
        ),
    ):
        return reasons
    body = job.description or ""
    for category, (titles, topics, signals) in RULES.items():
        title = match(job.title, titles + search.synonyms.get(category, ()))
        if (
            not title
            and category == "research_engineering"
            and match(job.title, ("hpc",))
            and match(job.title, ("engineer", "scientist"))
        ):
            title = "HPC + technical role"
        if (
            not title
            and category == "machine_learning"
            and match(job.title, ("ml", "ai"))
            and match(job.title, ("engineer", "scientist", "researcher"))
        ):
            title = "AI/ML + technical role"
        if title:
            reasons[category] = f"title: {title}"
            continue
        if category == "machine_learning":
            evidence = _ml_evidence(body, topics, signals)
            if evidence:
                reasons[category] = f"description: {evidence}"
            continue
        topic = match(body, topics)
        signal = match(body, signals)
        if topic and signal:
            reasons[category] = f"description: {topic} + {signal}"
    return reasons
