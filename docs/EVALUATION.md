# Technical-fit evaluation · v1

The offline evaluator compares two orderings of the same postings for one fixed profile. It makes no network requests. Do not pool labels for different profiles. If comparing profiles, evaluate each against its own labels and report both the individual results and their arithmetic mean.

## Reproduce the fictional benchmark

From the repository root with the virtual environment active, run

```sh
python -m job_scout.evaluation --profile examples/profile.example.toml \
  --search examples/search.example.toml --labels evaluation/synthetic-v1.csv
```

The [40 synthetic examples](../evaluation/synthetic-v1.csv) and their grades were authored for development and regression testing. **There are no human judgments in this benchmark.** The split was fixed before running the scorer. The test partition is still small, synthetic and written alongside the rules. It does not establish real-world accuracy.

| Partition | Method | Precision@10 | nDCG@10 |
| --- | --- | ---: | ---: |
| Development (20) | Distinct skill count | 0.700 | 0.923 |
| Development (20) | fit-v1 | 0.900 | 0.988 |
| Held out (20) | Distinct skill count | 0.600 | 0.848 |
| Held out (20) | fit-v1 | 0.700 | 0.896 |

Three postings were unscored in each partition. Only sponsorship is active in the example search. In expected and predicted order ELIGIBLE, INELIGIBLE, UNKNOWN, the confusion matrices have diagonals (5, 5, 10) and (5, 4, 11), respectively. All off-diagonal entries are zero, including unknowns labeled ineligible. These are simple templated policy statements, not a measure of legal or policy interpretation.

### Interpreting the errors

- On development data, s03 is a sales job with Python exposure. It enters the top ten even though its grade is 0. Only nine development cases are graded relevant.
- On the held-out split, s39 is a title-only Data Scientist posting. It matches the target category with just 25% coverage. Sparse matches can outrank richer evidence. The manager (s29) and sales engineer (s21) also matched technical language despite weak hands-on alignment.
- The simulation analyst (s26), computer vision engineer (s28) and quantitative strategist (s38) missed the top ten. They have relevant responsibilities but list tools or qualifications outside the example profile. Check whether those are truly necessary before discarding a job.
- The skill-count baseline also promotes a recruiter (s30) and DevOps engineer (s24). Its missed positives include s36 and s40. Inspect the printed IDs before changing any rules. Freeze a new test set for subsequent tuning.

## Create a private human-labeled dataset

1. Fix a candidate profile and a version of this rubric first. Sample across companies and categories, including ambiguous, sparse, unrelated and filtered roles. Avoid choosing only top-ranked results. Use the unranked CLI and open the original postings without viewing predicted scores.
2. Respect each board's retention rules. Record only permitted, sanitized text and local opaque IDs. Do not include credentials, personal notes or application history. Store the CSV in the ignored `private/` folder and keep terminal output private. Remove copies when no longer needed.
3. Start with the header of the [ten-row fictional example](../examples/relevance_labels.example.csv). The following command creates a new file without overwriting an existing one.

```sh
mkdir -p private
(set -C; head -n 1 examples/relevance_labels.example.csv > private/relevance_labels.csv)
```

4. Add one UTF-8 CSV row per job. Quote fields containing commas, double quotes or newlines using CSV conventions. Keep near-duplicates in one split, remove exact duplicates, and reserve at least ten unique jobs per evaluated split. Prefer more than ten, since Precision@10 cannot distinguish orders when there are exactly ten cases.
5. Grade technical relevance without considering sponsorship, location, seniority or eligibility. Set origin to `human` only for actual manually assigned grades. Never relabel generated judgments as human. Keep a private copy of the profile and label version for reproducibility.

| Grade | Technical relevance rubric |
| ---: | --- |
| 0 | Irrelevant responsibilities, even if a familiar keyword appears |
| 1 | Adjacent or insufficient evidence of hands-on alignment |
| 2 | Relevant work with meaningful transferable skills and some gaps |
| 3 | Excellent alignment in responsibilities, technical skills and domain experience |

| CSV field | Meaning |
| --- | --- |
| id | Required unique local identifier, used for deterministic ties |
| title, description | Required columns. Title must be present. Leave a missing description empty |
| label | Required integer from 0 to 3 using the rubric above |
| origin | Required, either human or synthetic throughout a file. Provenance is declared by the author |
| split | dev or test. Omit the entire column for a single test set |
| eligibility | Optional independent overall expected status under the supplied rules. Use ELIGIBLE, INELIGIBLE, UNKNOWN or empty for unlabeled |
| location, workplace_type | Optional normalized posting fields for eligibility checks |

```sh
python -m job_scout.evaluation --profile private/profile.toml \
  --search private/search.toml --labels private/relevance_labels.csv --split test
```

Omit `--search` if no search rules apply. Use `--split dev` for tuning. By default both available partitions are reported separately.

## Measurement

Ranking is evaluated **before** search exclusions, eligibility grouping, score thresholds and borderline review. This isolates relevance ordering from candidate constraints. It cannot measure whether a provider missed jobs or a filter hid them.

- The baseline counts distinct profile skill phrases found literally in the title or description. Both methods use stable ID ties. The scorer puts unscored jobs last.
- Precision@10 is the fraction of the first ten jobs graded 2 or 3.
- nDCG@10 sums `(2^grade - 1) / log2(position + 1)` for one-based positions 1–10 and divides by the ideal gain from sorting the full split by grade. Zero ideal gain yields zero.
- False positives are grades 0–1 in the top ten. False negatives are grades 2–3 outside it. More than ten relevant jobs guarantee some misses.
- The optional confusion matrix compares supplied eligibility judgments with the assessment alone. Unknowns assessed ineligible are counted separately. Empty eligibility labels are skipped.

## Phase IV-B comparison

```bash
python -m job_scout.comparison --labels private/human-v1/relevance_labels.csv \
  --profile private/profile.toml --search private/search.toml
```

The comparison uses the test split and the same profile and search for all technical methods. The application view uses borderline review. Pass the same optional `--priority` policy used for live retrieval. Keep output private.

Fit-v2 reuses the frozen fit-v1 evidence extractor after removing common boilerplate, URLs and ambiguous phrases. Satisfied alternatives can waive unlisted tools. Related research methods receive half credit. A recognized specialization missing from the profile counts as two potential gaps, explicit required gaps as one and incidental or preferred gaps as one quarter. These are heuristic assumptions. An unverified specialization alone cannot score a posting.

Each component contributes its active weight share times the match fraction times two confidence factors. Each factor is 0.5 plus half its input. The first input is the fraction of the component's evidence target reached, capped at one (four skills, two role signals, three experience signals, one preferred qualification). The second input is assessed weight coverage. The CLI shows raw component match percentages from the original extractor and final adjusted point contributions. Missing components remain unknown.

Optional human columns `seniority_suitability` and `geographic_suitability` use yes, no, unsure or blank. Compare every definite yes with every definite no on the same dimension, counting how often yes ranks first in each full ordering. These pairs share postings. Counts are descriptive and can reflect other dimensions. Also inspect the confusion counts and missing judgments in each top ten. Never substitute a technical grade or an uncertainty flag for authorization or a combined application judgment. The original diagnostic sample informed development, so reserve fresh independent judgments for validation.

## Phase IV-D diagnostics

Replay each frozen test sample separately. Keep output private.

```bash
python -m job_scout.diagnostics --profile private/profile.toml --search private/search.toml \
  --sample private/human-v1/sample.csv --labels private/human-v1/relevance_labels.csv
python -m job_scout.diagnostics --profile private/profile.toml --search private/search.toml \
  --sample private/ai-v1/sample.csv --labels private/ai-v1/comparison/relevance_labels_ai_v1.csv
```

The diagnostic verifies IDs, display numbers and provenance. Technical metrics cover the entire test split before shortlist rules. The application simulation uses borderline review. Precision counts yes divided by yes plus no within each queue. Recall counts the queue's yes entries divided by all yes entries. Unsure and missing judgments do not enter either denominator. Technical grades never supply missing application decisions. These samples informed rule development. They cannot measure independent performance.
