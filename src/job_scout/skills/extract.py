"""One strongest, traceable observation per posting and concept."""

import re
from collections.abc import Iterator
from dataclasses import dataclass

from job_scout.ranking import ALIASES

VERSION = "demand-1"
# Clusters are reporting dimensions. Membership never implies another match.
CLUSTERS = {
    "Programming": "python|c++|c|c#|r|java|javascript|typescript|julia|scala|go|rust|matlab|ruby|fortran|bash|swift|kotlin|perl",
    "ML methods": "machine learning|deep learning|computer vision|reinforcement learning|neural networks|graph neural networks|natural language processing|large language models|model evaluation|generative ai|transformer models|self-supervised learning",
    "ML tools": "pytorch|tensorflow|keras|scikit-learn|jax|xgboost|mlflow|hugging face",
    "Statistics": "statistics|statistical modeling|statistical inference|hypothesis testing|time series|regression analysis|bayesian inference|experimental design|a/b testing|causal inference|probability|forecasting|uncertainty quantification|data analysis|biostatistics",
    "Scientific methods": "scientific computing|numerical methods|linear algebra|numerical optimization|convex optimization|operations research|linear programming|mixed integer programming|numerical analysis|simulation|monte carlo|finite element analysis|computational fluid dynamics|molecular dynamics|differential equations|mathematical modeling|signal processing|control systems|statistical mechanics",
    "Scientific tools": "numpy|scipy|pandas|simulink|ansys|comsol|zemax|mathematica|solidworks|gurobi|labview|cadence|lammps|gromacs",
    "Computing": "distributed systems|distributed computing|parallel computing|high performance computing|cuda|mpi|openmp|gpu programming|gpu computing|apache spark|ray tracing",
    "Data": "sql|postgresql|mysql|mongodb|snowflake|databricks|airflow|kafka|hadoop|etl|data engineering|data pipelines|tableau|power bi|excel|data visualization|redis|dbt",
    "Infrastructure": "aws|azure|google cloud|cloud infrastructure|docker|kubernetes|terraform|linux|unix|git|ci/cd|jenkins|networking protocols",
    "Engineering": "embedded systems|robotics|computer graphics|software testing|webgl|html|css|react|node.js|grpc|real-time systems|firmware",
    "Physics": "quantum mechanics|quantum computing|computational physics|condensed matter|optics|photonics|optical design|spectroscopy|laser systems|plasma physics|electromagnetics|thermodynamics|materials science|fluid dynamics|radiation detection|cryogenics",
    "Devices": "semiconductor physics|semiconductor fabrication|semiconductor processing|semiconductor devices|microfabrication|lithography|thin films|metrology|device characterization|electrical characterization|materials characterization|instrumentation|data acquisition|oscilloscopes|electron microscopy|wafer testing|fpga|verilog|systemverilog|vhdl|asic|pcb design|tcad|analog design|circuit design|signal integrity|mems",
    "Quantitative finance": "quantitative research|systematic trading|algorithmic trading|market microstructure|portfolio optimization|portfolio construction|risk modeling|derivatives pricing|options pricing|backtesting|stochastic calculus|financial modeling|market making|factor models|alpha research|fixed income|order books|low latency trading",
    "Lab research": "computational chemistry|molecular modeling|bioinformatics|genomics|assay development|chromatography|mass spectrometry|molecular biology|cell culture|protein engineering",
}
FAMILY = {s: group for group, names in CLUSTERS.items() for s in names.split("|")}
SYNONYMS = {
    "c++": ("c plus plus", *ALIASES["c++"]),
    "pytorch": ("torch",),
    "scikit-learn": ALIASES["scikit-learn"],
    "statistics": ALIASES["statistics"],
    "monte carlo": (
        "monte carlo simulation",
        "monte carlo simulations",
        "monte carlo methods",
    ),
    "machine learning": ("ML",),
    "large language models": ("LLMs", "LLM", "large language model"),
    "natural language processing": ("NLP",),
    "high performance computing": ("HPC",),
    "computational fluid dynamics": ("CFD",),
    "finite element analysis": ("finite element methods", "FEA"),
    "experimental design": ("design of experiments",),
    "apache spark": ("Spark",),
    "postgresql": ("postgres",),
    "aws": ("amazon web services",),
    "google cloud": ("gcp", "google cloud platform"),
    "simulation": ("simulations",),
    "neural networks": ("neural network",),
    "options pricing": ("option pricing",),
    "go": ("golang",),
    "ci/cd": ("continuous integration and continuous deployment",),
}


# Reuse unambiguous baseline terms. Alternate spellings never expand to parents.
def key(text: str) -> str:
    return " ".join(
        text.lower().replace("-", " ").replace("modelling", "modeling").split()
    )


INDEX = {
    key(term): skill for skill in FAMILY for term in (skill, *SYNONYMS.get(skill, ()))
}


def pattern(term: str) -> str:
    return re.escape(term).replace(r"\ ", r"[\s-]+").replace("modeling", "modell?ing")


MATCH = re.compile(
    r"(?<!\w)(?:"
    + "|".join(pattern(x) for x in sorted(INDEX, key=lambda x: (-len(x), x)))
    + r")(?![\w+#])",
    re.IGNORECASE,
)
LANGUAGE = re.compile(
    r"\b(?:programming|languages?|python|c\+\+|java|sql|matlab|golang|scala|coding|proficiency in|experience (?:with|in)|proficient in|written in|program in)\b",
    re.IGNORECASE,
)


def identify(raw: str, near: str) -> str | None:
    skill = INDEX.get(key(raw))
    if not skill:
        return None
    if raw.lower() in ("r", "c", "go") and (
        raw not in ("R", "C", "Go")
        or not (LANGUAGE.search(near) or "C++" in near)
        or re.search(
            r"\bR\s*&\s*D|\bC[- ](?:suite|level)|\bGo (?:to|for|beyond)|Go-to", near
        )
    ):
        return None
    if (
        raw.lower()
        in ("ml", "mpi", "etl", "cpp", "fea", "hpc", "cfd", "nlp", "asic", "mems")
        and not raw.isupper()
    ):
        return None
    if (
        raw.lower() in ("react", "excel", "spark", "rust")
        and not raw[0].isupper()
        and not re.search(
            r"framework|pytorch|tensorflow|python|javascript|spreadsheet|programming|libraries|apache",
            near,
            re.IGNORECASE,
        )
    ):
        return None
    if skill == "cadence" and not re.search(
        r"\b(?:eda|virtuoso|design systems|allegro|synopsys|orcad|layout|circuit|spectre|tools|innovus)\b",
        near,
        re.IGNORECASE,
    ):
        return None
    if raw.lower() == "ml" and re.search(r"\d\s*ml\b", near, re.IGNORECASE):
        return None
    if raw.lower() == "torch" and re.search(
        r"weld|flame|cutting|solder|blowtorch", near, re.IGNORECASE
    ):
        return None
    return skill


STRENGTH = ("context", "requested", "preferred", "required")


@dataclass(frozen=True)
class Evidence:
    term: str
    excerpt: str
    kind: str
    confidence: str


HEAD = re.compile(
    r"\b(?:(?P<preferred>(?:preferred|desired|bonus) qualifications|nice[- ]to[- ]haves?|bonus points|preferred skills|preferred(?=:))"
    r"|(?P<required>(?:minimum|required|basic|essential) (?:qualifications|skills|requirements)|(?:job |technical )?requirements|must[- ]haves?(?=:)|required(?=:))"
    r"|(?P<requested>qualifications|what (?:you(?:'|’)ll (?:need|bring|do)|we(?:'|’)re looking for)|your (?:skills|background)|responsibilities|skills(?=:))"
    r"|(?P<context>(?-i:About|ABOUT) (?![Yy]ou\b)(?-i:[A-Z][\w.-]*)|about (?:us|our company|the company|the team)|company (?:overview|description)|who we are|our mission|additional information|benefits|compensation|equal opportunity|what we offer|about the role))\b(?=[:\s-]|$)",
    re.IGNORECASE,
)
BREAK = re.compile(
    r"[\n;•!?]|(?<!\bDr)\.(?=\s|$)|\s[-–]\s|,\s*(?:but|while|whereas)\s+|(?<=\s)(?=Experience (?:in|with)|Proficiency in|Ability to|Knowledge of|Very good knowledge|Strong knowledge)"
)
PREF = re.compile(
    r"\b(?:preferred|optional|an advantage|a (?:big |strong )?plus|desirable|bonus|nice to have|ideally|advantageous|helpful)\b",
    re.IGNORECASE,
)
REQ = re.compile(
    r"\b(?:must|required|mandatory|essential|requires?|need to have)\b", re.IGNORECASE
)
SIGNAL = re.compile(
    r"\b(?:experience|proficien\w*|fluency|familiar\w*|knowledge|understanding|skills?|expertise|ability|background|hands-on|competenc\w*|strong|you will|you’ll|you'll|using|develop|implement|build|maintain|design|analyze|apply|write|written software in|perform|train|conduct)\b",
    re.IGNORECASE,
)
IGNORE = re.compile(
    r"\b(?:helping customers put|we (?:use|build|leverage|develop|are|offer|provide|apply|combine)|our (?:technology|products|customers)|customers including|sitting at the intersection|is a pioneer|industrial hazards|don[’\x27]t require|do not require|we do not expect|world-class engineers|by using|our technology|our (?:company|team|platform|mission|product|stack)|potential hazards|physical hazards|hazards that|exposure to hazardous|see what|see how|work across|is building|is a leader|world leader|team of|teams of|publications in|conferences?|in the field of study|equal opportunity|visa sponsorship|export control|certification|certified|licen[sc]e|not (?:needed|required)|no (?:prior )?experience (?:needed|required))\b",
    re.IGNORECASE,
)
DEGREE = re.compile(
    r"\b(?:degree|bachelor|master|ph\.?d|doctorate|bs|ms)\b.{0,35}\bin\b", re.IGNORECASE
)


def strength(part: str, start: int, end: int, section: str) -> str:
    before, after = part[:start], part[end:]
    if (
        section == "context"
        and not REQ.search(part)
        and not PREF.search(part)
        and not re.search(
            r"\b(?:you (?:will|must|have|bring|need)|written software in)\b",
            part,
            re.IGNORECASE,
        )
    ):
        return "context"
    if (
        IGNORE.search(part)
        or re.search(r"\bfeeding (?:the |our )?$", before, re.IGNORECASE)
        or DEGREE.search(before[-70:])
        or re.match(r"\s+(?:teams?|engineers?|conferences?)\b", after, re.IGNORECASE)
        and re.search(r"collaborate|communicate|work with", before, re.IGNORECASE)
        or re.search(
            r"\bno (?:prior )?(?:experience (?:in|with) )?$", before, re.IGNORECASE
        )
        or re.search(r"(?i)(?:https?://|www\.)\S*$", before)
    ):
        return "context"
    # A parenthetical example stack rarely establishes individual mandates.
    examples = bool(
        re.search(
            r"\b(?:tools|frameworks|languages|libraries|platforms|software)\s*\([^)]*$",
            before,
            re.IGNORECASE,
        )
    )
    # Local modifiers override a section. Do not promote one example in a list
    # of alternative languages into a mandatory individual qualification.
    left = re.split(r",|\band\b", before, flags=re.IGNORECASE)[-1]
    right = re.split(r",|\band\b", after, flags=re.IGNORECASE)[0]
    local = left + " " + right
    if (
        re.search(r"\b(?:preferred|optional|a plus)\b", after[:26], re.IGNORECASE)
        and not REQ.search(local)
        and not re.search(r"\b(?:but|and)\b", after[:26], re.IGNORECASE)
    ):
        return "preferred"
    if (
        PREF.search(local)
        or (section == "preferred" and not REQ.search(local))
        or (
            PREF.search(part)
            and not REQ.search(part)
            and not re.search(r"\bbut\b", part, re.IGNORECASE)
        )
    ):
        return "preferred"
    if (
        REQ.search(local)
        or section == "required"
        or (REQ.search(part) and not PREF.search(part))
    ):
        return (
            "requested"
            if examples
            or re.search(
                r"\bor\b|such as|e\.g\.|one of|including|for example|etc\b",
                part,
                re.IGNORECASE,
            )
            else "required"
        )
    if section == "requested" or SIGNAL.search(part):
        return "requested"
    return "context"


def extract(
    body: str,
    *,
    matcher: re.Pattern[str] = MATCH,
    lookup: dict[str, str] | None = None,
    excluded: tuple[tuple[int, int], ...] = (),
) -> dict[str, Evidence]:
    found: dict[str, Evidence] = {}
    for skill, evidence, _, _ in mentions(
        body, matcher=matcher, lookup=lookup, excluded=excluded
    ):
        if skill not in found or STRENGTH.index(found[skill].kind) < STRENGTH.index(
            evidence.kind
        ):
            found[skill] = evidence
    return found


def mentions(
    body: str,
    *,
    matcher: re.Pattern[str] = MATCH,
    lookup: dict[str, str] | None = None,
    excluded: tuple[tuple[int, int], ...] = (),
) -> Iterator[tuple[str, Evidence, str, int]]:
    """Yield observations with their local clause and term offset before reduction."""
    if not body:
        return
    section = ""
    offset = 0
    for header in [*HEAD.finditer(body), None]:
        if (
            header
            and header[0].islower()
            and header.start()
            and body[header.start() - 1] != "\n"
            and body[header.end() : header.end() + 1] != ":"
        ):
            continue
        if (
            header
            and header[0].lower() == "required"
            and re.search(r"\bnot $", body[: header.start()], re.IGNORECASE)
        ):
            continue
        stop = header.start() if header else len(body)
        for split in [*BREAK.finditer(body, offset, stop), None]:
            limit = split.start() if split else stop
            part = body[offset:limit]
            for hit in matcher.finditer(part):
                start, end = hit.span()
                if excluded and any(a <= offset + start < b for a, b in excluded):
                    continue
                near = part[max(0, start - 50) : end + 50]
                skill = (
                    identify(hit[0], near)
                    if lookup is None
                    else lookup.get(key(hit[0]))
                )
                if not skill:
                    continue
                kind = strength(part, start, end, section)
                excerpt = body[max(0, offset + start - 100) : offset + end + 80]
                yield (
                    skill,
                    Evidence(
                        hit[0],
                        excerpt,
                        kind,
                        "high"
                        if kind in ("required", "preferred")
                        else "medium"
                        if kind == "requested"
                        else "low",
                    ),
                    part,
                    start,
                )
            if split:
                offset = split.end()
        if header:
            section = header.lastgroup or ""
            offset = header.end()
