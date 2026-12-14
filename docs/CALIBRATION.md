# Offline ranking diagnostics

Run at the repository root with the pilot's Python environment. The initial dataset
is an immutable review of one mixed queue. It is development data. Real labels,
private settings, the database and reports stay outside version control.

## Reproduce a review

For initial import only, supply the original private Markdown review table.
The seven columns in order are review rank, persistent numeric ID, employer, title,
historical fit, historical priority and human grade. Preserve the supplied spelling
and decimal precision. The importer accepts the original pipe-delimited layout.

```sh
python -m job_scout eval validate --dataset reviewed-top30 --import-markdown "$REVIEW_PATH"
python -m job_scout eval validate
python -m job_scout eval baseline
python -m job_scout eval explain --job-id "$JOB_ID"
python -m job_scout eval compare
```

The directory `private/reviewed-top30/v1/` holds the following files.

- `labels.csv` stores the supplied order, scores, identity, review date and labels.
  Source is human. Notes stay empty. Ordered assignment and full snapshot digests
  protect this version against swaps and edits. Re-import only verifies existing data.
  Use a new version for corrections. Keep a secure backup of the review and local database.
- `cases.csv` is a development split exported by validate for the existing evaluation
  reader. It includes stored descriptions. Operational feedback has different semantics.
- `baseline.md`, `baseline.json`, `compare.md` and `compare.json` are regenerated
  on demand. The JSON includes ranks, distributions, discovery tags, cue excerpts,
  scoring components, profile matches, unknowns, application factors and freshness.
  Treat posting excerpts as untrusted text. Missing excerpts only mean a cue was not detected.

Each run opens a single read-only SQLite snapshot. IDs are never remapped. Employer
and title comparisons ignore case, punctuation and spacing. Scores use the current
private profile, search and local policy through the daily assessment path. Reproducing
results requires the same code, settings and stored posting content. The historical
score columns never change. Age is assessed at the end of the UTC review day.
A year or more triggers verification. No inference about closure follows.

## Interpretation

Sort numeric scores descending, breaking ties by ascending persistent ID. Report the
original mixed order separately. Unscored items retain null ranks outside numeric
pools. Precision counts only grade 3 among up to K available jobs. Weak counts use
grade 1. nDCG uses gain 2^grade − 1 and discount 1/log2(rank + 1), with the ideal
ordering of the same pool. Spearman uses average ranks for ties. Undefined values
are null. Overlapping discovery tags each receive one count per job. Relevant
coverage includes grades 2 and 3. Do not sum categories or infer population recall.
There is no discrete score-to-grade mapping. Technical judgments cannot validate
application urgency.

## Opt-in experiments

A uses unchanged fit-v3. B tests one specialist discount of 25%, or 10% for
production software, when a qualification and supporting work evidence occur
without a listed specialty. C also recovers one quarter of remaining points for
specific measurement or quantitative research pathways with corresponding profile
evidence. Credits never stack with discounts. Existing critical gaps are left alone.
The magnitudes are exploratory. Both reuse the existing application formula.
Neither experiment reads ratings, IDs or employer names to compute adjustments.

B needs ongoing review of synonyms, optional wording and qualification alternatives.
C adds cross-checks against profile vocabulary and risks counting prior evidence
twice. Validate on independently reviewed openings before considering promotion.
