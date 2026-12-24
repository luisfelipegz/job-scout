# Offline technical dataset

Run `.venv/bin/python -B training_dataset.py` from the repository root with the local databases idle. The builder uses archived human grades and descriptions, the read-only Legacy identity graph and the effective Web skills reader. It does no discovery, scoring, splitting or training.

Each private build lives under `private/training/technical-1/<manifest digest>/`. The manifest hashes the input files and output JSON Lines files. The same content reuses the same directory and conflicting bytes fail verification. Keep this directory private.

* In examples.jsonl, job is the reviewed ID and group is the canonical ID. Source plus key identifies the judgment. Text_source references the archived record. Preserve grades 0 irrelevant, 1 adjacent, 2 relevant, 3 excellent. Use only the final historical worksheet grade. Never substitute automated scores or Web dispositions.
* Conflicts.jsonl holds all events with disagreeing technical grades. Excluded.jsonl separates unlinked grades, eligibility-only judgments and unavailable text. Duplicates.jsonl preserves matching repeat grades. Filenames are lowercase.
* Select the first usable archived text in manifest source order. Human worksheets and top-30 cases come before H1 review Markdown and the dated refresh database. The latter is a batch snapshot and cannot prove exactly what appeared at judgment time. Folder dates alone do not establish review dates.
* Keep canonical groups and normalized description hashes together across splits. Check near duplicates and hold out employers using employer_group. Use dated judgments only for chronological tests. Do not use provenance, ratings, notes or subsequent outcomes as predictors.
* Skills.jsonl captures today's effective skill IDs and independent practical and theoretical assessments. This supports retrospective personalization only. Future features can join verified competency IDs to the existing extractor's required, preferred and requested evidence, preserving confidence and missingness. No extracted requirements means unknown. Do not infer levels from neighboring skills.

## User-initiated retraining

Job Discovery runs **Retrain Neural Network** separately from discovery. The worker
keeps approved technical-1 grades 0–3 unchanged. Web ratings measure perceived fit.
Strong Fit maps to 3, Worth Reviewing to 2 and Skip to 1 as a weak-fit proxy.
Web has no explicit irrelevant grade. Skips can reflect practical constraints,
so these proxies may introduce noise. Neither notes, archive decisions, applications
nor automated scores generate labels. A rating on an archived lead still counts.

Canonical posting matches count once. Disagreements stay excluded for review.
Unverified descriptions and uninterpretable feedback are excluded. Private snapshots
record label origins, exclusions, description digests, effective Skills and verified
support fingerprints. Features are rebuilt for the fixed 12-input, four-unit tanh
network. Five-fold checks reuse historical folds and keep identical normalized
descriptions together. Comparisons on shared historical jobs are retrospective.
A small or unchanged dataset offers little evidence of improved ranking.

Candidates live under private/training/candidates-1 by snapshot hash. Only a
validated, changed network with current inputs and the expected active parent
can be activated. **Activate New Model** atomically switches private/training/active.json.
**Roll Back Model** switches to the previous verified snapshot. Without a pointer,
discovery uses final-1. These actions never rewrite leads. The next discovery uses
the selected model. A shared lock prevents simultaneous discovery and model changes.

## Type checking frozen experiments

Run the following from the repository root with the ML interpreter installed.

```sh
MYPYPATH=src .venv/bin/python check_training_types.py --python-executable /opt/anaconda3/bin/python3
```

Four experiment manifests pin the exact bytes of their Python scripts. The
checker uses mypy's `--shadow-file` option to supply static annotations for
those scripts in a temporary directory. It checks their complete bodies and
fails if the annotated expressions drift. Direct mypy invocation without the
checker omits these annotations. Runtime and artifact verification always
use the original scripts.
