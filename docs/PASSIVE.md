# Passive feedback for experimental ranking

Daily discovery keeps using fit-v3. Normal tracking records decisions against
the evaluation available at the time. Recording a new choice keeps the earlier
decision. The existing Sheets reconciliation and confirmed application links
also preserve dated submission observations locally. No extra rating or
spreadsheet column is needed.

## What a decision means

| Evidence | Use |
|---|---|
| Interested with a technical reason | Positive technical judgment |
| Not qualified with a technical reason | Negative technical judgment |
| Interested without a reason or with a preference reason | Positive personal preference |
| Not interested without a reason or with a preference reason | Negative personal preference |
| Skipped or dismissed with an explicit preference reason | Negative personal preference |
| Recorded application | Behavioral evidence of preference only |
| Eligibility, timing or seniority reason | Context only |
| Unexplained skip or dismissal, revisit, reset, missing feedback | No label |

An employer rejection never supplies a technical label. A displayed job does
not establish that it was read. An imported status without a reliable action
time is retained for audit only. The existing human benchmark stays separate.

## Offline export

Run `python -m job_scout eval passive` to rebuild owner-only files in
`private/passive/`. This uses local SQLite and does not contact Sheets.
The usual local schema upgrade imports verified matches without editing
existing decisions, evaluations, tracker rows or sync bindings.

* `events.jsonl` records event and posting IDs, canonical group, employer ID,
  action, structured reason, provenance, event and observation times, quality,
  exclusions and available evaluation evidence. Model, rules, input and
  content versions identify the assessment. No notes or raw descriptions are
  exported. A missing snapshot stays empty.
* `train.jsonl` and `test.jsonl` contain one row per accepted group and target.
  Fit each target separately. Only `x` is a predictor vector. It contains
  counts of matches, gaps and unknowns, recognized skill indicators and
  categories when the historical assessment is uniquely identifiable.
  Use `y` as the binary label and `weight` as a sample weight. Event and
  group IDs are for auditing. Eligibility, employer, priority, old scores,
  queue and feedback are excluded from the vector.
* `report.txt` shows exclusions, sample composition, readiness and fixed
  baselines. Empty splits mean there is no usable evidence for that split.

Local actions use their recorded evaluation and recording timestamp. For a
known application date, prefer the dated record over a later local Applied
action. Use only an assessment before the earliest possible start of that
calendar day (UTC+14). This conservative rule sacrifices some same-day
examples. An application predating discovery remains in the audit log.
Superseded or ambiguous tracker matches and approximate legacy snapshots
are ineligible for training.

## Leakage and selection bias

Keep the first usable signal per verified posting group and target. Later
decisions remain visible in the audit file. Reserve the last fifth of distinct
feedback days, rounded up, when at least two days exist. Training events must
also have been observed before the cutoff. A group already used on an earlier
day cannot cross into the holdout, even for another target. Known duplicates
use the same employer and requisition or canonical URL checks as discovery.
Undetected duplicates remain possible.

Training weights give each employer equal total weight per target. The
initial readiness rules require 100 training groups with at least 25 per
class, 30 later test groups with at least 10 per class, and ten training days.
Each split needs five employers, at most 30% from one employer and evidence
from multiple recommendation queues. These are pilot guardrails, not a
statistical guarantee. Check queue and category exposure before any experiment.
Observed choices are biased toward jobs the existing ranking surfaced.
Treat a repeatedly inspected holdout as diagnostic and reserve fresh later
events for any promotion decision.

The report compares a constant score, skill count and recorded technical fit.
Application priority is an additional reference for preference only. Pair
accuracy compares every positive with every negative and gives ties half
credit. Binary nDCG@10 averages gains across tied ranks. Missing scores sort
last. Both metrics require both classes. The comparison describes a pooled
set of labeled decisions, not the full set of jobs a user could have seen.
Start with a regularized linear ranker in isolation if evidence becomes
sufficient. No model fitting, automatic reranking or deployment is enabled.
