"""Granular navigation and direct matches. Edges never confer competence."""

import re
from collections.abc import Iterable
from functools import cache

from .extract import FAMILY, Evidence, extract, key, pattern

VERSION = "granular-1"
DOMAINS = {
    "machine learning",
    "simulation",
    "statistics",
    "scientific computing",
    "optimization",
    "quantitative research",
    "physics",
    "data engineering",
    "instrumentation",
    "robotics",
    "computational research",
    "materials science",
    "cloud infrastructure",
    "financial modeling",
}
SUBDOMAINS = {
    "classical machine learning",
    "probabilistic machine learning",
    "deep learning",
    "reinforcement learning",
    "computer vision",
    "natural language processing",
    "generative ai",
    "large language models",
    "neural networks",
    "monte carlo",
    "stochastic simulation",
    "particle transport",
    "financial simulation",
    "numerical methods",
    "numerical optimization",
    "statistical modeling",
    "statistical inference",
    "data analysis",
    "time series",
    "biostatistics",
    "numerical analysis",
    "operations research",
    "distributed computing",
    "parallel computing",
    "high performance computing",
    "computational physics",
    "optics",
    "photonics",
    "quantum computing",
    "semiconductor physics",
    "semiconductor processing",
    "systematic trading",
    "computational chemistry",
    "bioinformatics",
    "scientific instrumentation",
    "statistical simulation",
    "numerical simulation",
    "particle physics",
    "unsupervised learning",
    "research software",
    "distributed systems",
    "embedded systems",
    "mathematical modeling",
    "probability",
    "linear algebra",
    "differential equations",
    "financial mathematics",
}

# Only these new identifiers receive extra matching patterns.
SPECIAL = {
    "classical machine learning": ("classical ML",),
    "probabilistic machine learning": ("probabilistic ML",),
    "linear regression": (),
    "logistic regression": (),
    "decision trees": ("decision tree",),
    "random forests": ("random forest",),
    "gradient boosting": ("gradient boosted trees",),
    "support vector machines": ("support vector machine",),
    "clustering algorithms": ("k-means clustering", "hierarchical clustering"),
    "feedforward neural networks": ("feedforward neural network",),
    "convolutional neural networks": ("convolutional neural network",),
    "model deployment": ("deploying models", "deploy models", "model serving"),
    "model training": ("training models", "train models"),
    "model validation": (),
    "particle transport": ("radiation transport",),
    "stochastic simulation": (),
    "financial simulation": (),
    "financial mathematics": (),
    "geant4": ("geant 4",),
    "monte carlo particle transport": ("monte carlo radiation transport",),
    "particle event generation": ("particle event generators",),
    "radiation energy deposition modeling": ("energy deposition modeling",),
    "monte carlo integration": ("monte carlo numerical integration",),
    "monte carlo uncertainty propagation": (),
    "monte carlo option pricing": ("monte carlo derivatives pricing",),
    "monte carlo risk scenarios": ("monte carlo risk scenario analysis",),
    "stochastic differential equation simulation": (),
    "structural finite element analysis": ("finite element structural simulation",),
    "numerical differential equation solving": (
        "numerical solution of differential equations",
    ),
}
ALIASES = {
    key(term): name for name, terms in SPECIAL.items() for term in (name, *terms)
}
EXTRA = re.compile(
    r"(?<!\w)(?:"
    + "|".join(pattern(t) for t in sorted(ALIASES, key=lambda t: (-len(t), t)))
    + r")(?!\w)",
    re.IGNORECASE,
)
TOOLS = {
    "geant4",
    "cuda",
    "mpi",
    "openmp",
    "apache spark",
    "sql",
    "postgresql",
    "mysql",
    "mongodb",
    "snowflake",
    "databricks",
    "airflow",
    "kafka",
    "hadoop",
    "tableau",
    "power bi",
    "excel",
    "redis",
    "dbt",
    "webgl",
    "html",
    "css",
    "react",
    "node.js",
    "grpc",
    "oscilloscopes",
    "fpga",
    "verilog",
    "systemverilog",
    "vhdl",
    "tcad",
}
APPLICATIONS = {
    "model deployment",
    "model training",
    "model validation",
    "model evaluation",
    "monte carlo option pricing",
    "monte carlo risk scenarios",
    "monte carlo particle transport",
    "particle event generation",
    "radiation energy deposition modeling",
    "structural finite element analysis",
    "options pricing",
    "derivatives pricing",
    "portfolio optimization",
    "risk modeling",
    "wafer testing",
    "device characterization",
    "electrical characterization",
    "materials characterization",
    "data acquisition",
    "data pipelines",
    "optical design",
    "circuit design",
    "pcb design",
}
UNCLEAR = {"distributed/cloud computing", "transformers", "simulation and modeling"}
PARENTS = {
    "machine learning": "classical machine learning|deep learning|reinforcement learning|probabilistic machine learning|self-supervised learning|generative ai",
    "classical machine learning": "decision trees|random forests|gradient boosting|support vector machines|clustering algorithms",
    "statistics": "statistical modeling|statistical inference|hypothesis testing|experimental design|biostatistics|causal inference|regression analysis|time series",
    "regression analysis": "linear regression|logistic regression",
    "statistical inference": "bayesian inference",
    "deep learning": "graph neural networks|convolutional neural networks|transformer models",
    "neural networks": "graph neural networks|feedforward neural networks|convolutional neural networks|transformer models",
    "simulation": "particle transport|stochastic simulation|financial simulation|computational fluid dynamics|molecular dynamics|finite element analysis",
    "stochastic simulation": "monte carlo|stochastic differential equation simulation",
    "monte carlo": "monte carlo particle transport|monte carlo uncertainty propagation|monte carlo integration|monte carlo risk scenarios|monte carlo option pricing",
    "particle transport": "monte carlo particle transport",
    "financial simulation": "monte carlo option pricing|monte carlo risk scenarios",
    "finite element analysis": "structural finite element analysis",
    "scientific computing": "numerical methods|parallel computing|high performance computing",
    "numerical methods": "numerical differential equation solving|monte carlo integration|numerical optimization",
    "optimization": "convex optimization|linear programming|numerical optimization|portfolio optimization",
    "physics": "computational physics|semiconductor physics|optics|quantum mechanics|fluid dynamics|condensed matter|thermodynamics|plasma physics",
}
Edge = tuple[str, str, str]
EDGES: tuple[Edge, ...] = (
    tuple(
        (child, "is_a", parent)
        for parent, children in PARENTS.items()
        for child in children.split("|")
    )
    + (
        ("geant4", "uses", "monte carlo particle transport"),
        ("geant4", "applied_in", "particle transport"),
        ("particle event generation", "applied_in", "simulation"),
        ("radiation energy deposition modeling", "applied_in", "particle transport"),
        ("monte carlo option pricing", "uses", "stochastic simulation"),
        ("monte carlo option pricing", "uses", "financial mathematics"),
        ("monte carlo option pricing", "applied_in", "quantitative research"),
        ("statistical inference", "related_to", "model evaluation"),
        ("statistical modeling", "related_to", "machine learning"),
        ("generative ai", "related_to", "deep learning"),
        ("numerical differential equation solving", "applied_in", "simulation"),
        ("scientific computing", "related_to", "simulation"),
        ("molecular dynamics", "applied_in", "computational chemistry"),
        ("backtesting", "applied_in", "quantitative research"),
        ("portfolio optimization", "applied_in", "quantitative research"),
        ("portfolio construction", "applied_in", "quantitative research"),
        ("risk modeling", "applied_in", "financial modeling"),
        ("optical design", "applied_in", "optics"),
        ("data acquisition", "applied_in", "scientific instrumentation"),
        ("electrical characterization", "applied_in", "instrumentation"),
        ("particle transport", "applied_in", "physics"),
        ("model evaluation", "related_to", "model validation"),
        ("model training", "related_to", "model deployment"),
        ("feedforward neural networks", "applied_in", "machine learning"),
        ("experimental design", "applied_in", "computational research"),
        ("scientific computing", "applied_in", "computational research"),
        ("molecular dynamics", "applied_in", "materials science"),
        ("materials characterization", "applied_in", "materials science"),
        ("control systems", "applied_in", "robotics"),
        ("computer vision", "applied_in", "robotics"),
        ("aws", "applied_in", "cloud infrastructure"),
        ("azure", "applied_in", "cloud infrastructure"),
        ("google cloud", "applied_in", "cloud infrastructure"),
        ("kubernetes", "applied_in", "cloud infrastructure"),
        ("pytorch", "applied_in", "deep learning"),
        ("tensorflow", "applied_in", "deep learning"),
        ("jax", "applied_in", "deep learning"),
        ("sql", "applied_in", "data engineering"),
        ("apache spark", "applied_in", "data engineering"),
        ("numerical simulation", "related_to", "simulation"),
        ("statistical simulation", "related_to", "simulation"),
        ("monte carlo", "applied_in", "scientific computing"),
        ("linear algebra", "prerequisite_for", "neural networks"),
        ("options pricing", "applied_in", "quantitative research"),
        ("derivatives pricing", "applied_in", "quantitative research"),
        ("finite element analysis", "applied_in", "scientific computing"),
        ("data pipelines", "applied_in", "data engineering"),
        ("device characterization", "applied_in", "instrumentation"),
        ("data acquisition", "applied_in", "instrumentation"),
        ("neural networks", "applied_in", "machine learning"),
        ("computer vision", "related_to", "machine learning"),
        ("natural language processing", "related_to", "machine learning"),
        ("large language models", "related_to", "deep learning"),
        ("linear regression", "applied_in", "classical machine learning"),
        ("logistic regression", "applied_in", "classical machine learning"),
        ("unsupervised learning", "related_to", "machine learning"),
        ("scikit-learn", "applied_in", "classical machine learning"),
    )
    + tuple(
        (n, "applied_in", "machine learning")
        for n in (
            "model deployment",
            "model training",
            "model evaluation",
            "model validation",
            "pytorch",
            "tensorflow",
            "jax",
            "keras",
        )
    )
    + tuple(
        (n, "applied_in", "neural networks")
        for n in ("pytorch", "tensorflow", "jax", "keras")
    )
)


def validate(edges: Iterable[Edge]) -> None:
    parents: dict[str, set[str]] = {}
    for child, relation, parent in edges:
        if relation == "is_a":
            parents.setdefault(child, set()).add(parent)
    done = set()

    def visit(node: str, path: set[str]) -> None:
        if node in path:
            raise ValueError("Cyclic is_a relationship")
        if node not in done:
            for p in parents.get(node, ()):
                visit(p, path | {node})
            done.add(node)

    for node in parents:
        visit(node, set())


validate(EDGES)


def kind(name: str) -> str:
    if name in DOMAINS:
        return "domain"
    if name in SUBDOMAINS:
        return "subdomain"
    if name in APPLICATIONS:
        return "application"
    if name in TOOLS or FAMILY.get(name) in (
        "Programming",
        "Scientific tools",
        "ML tools",
        "Infrastructure",
    ):
        return "tool"
    if name in FAMILY or name in SPECIAL:
        return "method"
    return "custom"


def broad(name: str) -> bool:
    return name in DOMAINS or name in SUBDOMAINS


@cache
def descendants(name: str) -> frozenset[str]:
    result = {name}
    for child, relation, parent in EDGES:
        if parent == name and relation == "is_a":
            result.update(descendants(child))
    return frozenset(result)


def domain(term: str) -> set[str]:
    name = {"ml": "machine learning", "simulation and modeling": "simulation"}.get(
        key(term), key(term)
    )
    if not broad(name):
        raise ValueError("Unknown domain or subdomain")
    nodes = set(descendants(name))
    # Include tools for browsing only, without traversing related fields.
    return nodes | {
        a for a, r, b in EDGES if b in nodes and r in ("applied_in", "related_to")
    }


def links(name: str) -> list[str]:
    return [f"{a} {r} {b}" for a, r, b in EDGES if name in (a, b)]


def extra(body: str) -> dict[str, Evidence]:
    if not EXTRA.search(body):
        return {}
    return extract(body, matcher=EXTRA, lookup=ALIASES)
