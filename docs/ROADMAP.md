# Job Scout roadmap

**Status** — Phase 5 implemented locally, pending review and a live pilot. Versions are proposed milestones. See [requirements](REQUIREMENTS.md) for the acceptance criteria behind each FR identifier.

Each phase builds on the preceding one. Phase 5 completes the local MVP. Sheets and scheduled runs remain optional. Before closing a phase, update usage documentation, add automated tests for new behavior, run the relevant suite and record limitations. Keep default tests offline and free of credentials.

## Phase 0 — Foundation

- [x] Initialize the public repository with a README and Python ignore rules.
- [x] Document requirements, privacy boundaries and delivery milestones.
- [x] Establish a typed Python package, command-line entry point, development setup and offline test suite.
- [x] Document the supported Python version and review proposed dependencies before adoption.
- [x] Add synthetic fixtures and a fictional public configuration template. Check that real preferences, records and secrets remain ignored.

**Exit check** — A fresh checkout can run the initial tests without network access or private configuration.

## Phase 1 — Greenhouse retrieval · v0.1.0

Covers FR-001, FR-006, FR-015 and FR-016.

- [x] Document permitted use, retention, attribution and request limits before any live checks.
- [x] Define the common record and implement a Greenhouse adapter for one configured board.
- [x] Display normalized results and a sanitized run summary in the terminal.
- [x] Test missing fields, malformed records, timeouts, throttling and denied access with synthetic responses.

**Exit check** — An opt-in run against a permitted public board displays normalized openings. Offline tests distinguish a complete empty result from a failed request.

## Phase 2 — Configuration and multiple providers · v0.2.0

Covers FR-002 through FR-006 and FR-016. FR-005 starts with board selection. Validate search rules and hard constraints in Phase 3, then weights and thresholds in Phase 4.

- [x] Validate company lists, board identifiers, supported providers and enabled flags. Keep private board selections separate from public examples.
- [x] Review source policies for Lever and Ashby and add adapters using the shared contract.
- [x] Run common contract tests for every provider, including completeness and pagination where applicable.

**Exit check** — One run handles all three provider fixtures. An unavailable board produces an explicit partial result while other boards succeed. Invalid configuration prevents requests.

## Phase 3 — Classification and eligibility · v0.3.0

Covers FR-007, FR-008 and FR-017.

- [x] Implement configurable classification across the four target categories, synonyms and exclusions.
- [x] Evaluate work authorization, sponsorship, seniority and other mandatory rules independently of technical fit.
- [x] Test missing and conflicting evidence, explicit failures, disabled rules and multiple simultaneous constraints.

**Exit check** — An otherwise matching job with unknown sponsorship appears for review. A confirmed hard failure takes precedence over unknowns. Every decision has a private explanation.

## Phase 4 — Explainable ranking and evaluation · v0.4.0

Covers FR-009, FR-010, FR-017 and FR-018.

- [x] Implement configurable deterministic scoring, evidence coverage, thresholds, explanations and stable tie-breaking.
- [x] Provide 40 synthetic cases with illustrative grades for a fictional profile. Version the rubric and freeze development and held-out splits before tuning.
- [x] Record baseline Precision@10, nDCG@10, unscored counts, eligibility confusion matrix and unknown-case false exclusions.
- [x] Test sparse evidence and verify that changing only a hard constraint leaves technical scores unchanged.

See the [evaluation guide](EVALUATION.md) for the synthetic benchmark and the separate private labeling workflow. The first human sample is now a development diagnostic.

### Phase IV-B — Technical evidence and application priority

- [x] Preserve fit-v1 and compare evidence-aware fit-v2 with both baselines.
- [x] Separate geography, seniority and work authorization from the technical ranking.
- [x] Provide technical, application, unsuitable and full audit views.
- [x] Report available suitability judgments separately, preserving missing labels.
### Phase IV-C and IV-D — Blinded AI review and application queues

- [x] Keep AI-generated judgments separate from the human technical sample.
- [x] Add evidence-based specialization checks and separate priority and review queues in fit-v3.
- [x] Replay both inspected samples as development diagnostics.

The proposed Phase 5 pilot will run locally once daily for seven days. Store private posting IDs and change history, preserve decisions and handle incomplete boards without false closures. Review new priority jobs and a small selection of unresolved cases. Track duplicates, retrieval failures, useful leads and review time. Defer external integrations and automated applications.

**Exit check** — A documented offline run reproduces the same scores, ordering and metrics. Review the largest ranking errors and record the baseline's limitations.

## Phase 5 — Discovery history and local MVP · v0.5.0

Covers FR-011, FR-012 and FR-016.

- [x] Define the storage interface, SQLite schema, unique keys, migrations and transaction boundaries.
- [x] Track first and last observation, content changes, possible closure and reappearance.
- [x] Preserve history on partial scans and rescore stored jobs after preferences change.
- [x] Test interrupted writes, restart, repeated retrieval and distinct jobs sharing a title.

- [x] Add private feedback, application status history and a [manual daily digest](DAILY.md).
- [x] V-E0 adds eight overlapping discovery areas and audits category-only exclusions independently of fit-v3.
- [x] V-E1 adds a persistent registry, source health, paced retrieval, resumable board checkpoints and reversible cross-source links.
- [x] V-E2 expanded the live pilot from 31 to 71 employers across eight areas. See the [board verification workflow](DAILY.md#expanding-employer-coverage). Review results before the next expansion.
- [x] V-F adds publication provenance, freshness-aware daily ordering and an Apply ASAP section for recent priority matches.
- [ ] Measure coverage, failures and incremental relevant opportunities before growing to 300 and later 500+ employers. Require explicit access and retention policies for future general and specialist search services.
- [ ] Run a seven-day local pilot after review.

**Exit check** — Run the local pipeline twice against the same fixtures across separate processes. The second run adds no duplicates. A changed job retains its original discovery date and a failed scan closes nothing.

## Phase 6 — Dedicated Google Sheets output · v0.6.0

Covers FR-013 and FR-016.

- [ ] Configure least-privilege access to a dedicated private discovery spreadsheet. Validate its identity and schema before writing.
- [ ] Export approved columns only. Keep application history, notes and sensitive eligibility evidence outside the integration.
- [ ] Persist pending exports with discovery updates and reconcile rows by stable key on retry.
- [ ] Test quotas, unsafe cell text, unexpected headers and an interruption after a successful write.

**Exit check** — Retrying an interrupted export leaves one row per opportunity. A test double confirms no request targets an existing application tracker. Verify live behavior only in a dedicated test sheet.

## Phase 7 — Durable scheduled execution · v0.7.0

Covers FR-011 through FR-016. Durable state and recovery tests are prerequisites for enabling the schedule.

- [ ] Select a private durable backend based on cost, access controls, backup support and recovery needs. Start by evaluating managed relational storage.
- [ ] Run the storage contract suite against the selected backend. Document migration from local history and test backup restoration in isolation.
- [ ] Configure a manual GitHub Actions run with scoped secrets, restricted permissions, concurrency control and sanitized summaries.
- [ ] Test fresh runners, concurrent starts, unavailable storage, interrupted transactions and pending export recovery.
- [ ] Enable scheduled execution only after the recovery checks pass. Document failure notification and manual reruns.

**Exit check** — Two independent runners share discovery history without relying on caches or artifacts. Replaying an interrupted run creates no duplicate records or sheet rows. A storage outage stops publication without resetting history.

## Phase 8 — Portfolio release · v1.0.0

Covers FR-001 through FR-018.

- [ ] Publish setup instructions, an architecture diagram, synthetic examples, evaluation results and known limitations.
- [ ] Verify continuous integration, test coverage, privacy boundaries and source policy documentation.
- [ ] Document troubleshooting, data deletion, backups and optional integration setup.

**Exit check** — A new developer can reproduce the local demonstration and baseline evaluation from public materials alone. Verify release contents contain no personal data or secrets.

## Future experiments

- [ ] Compare semantic retrieval and LLM-based reranking separately against the frozen deterministic baseline. Use synthetic inputs, record model and prompt versions, and repeat runs to measure variability.
- [ ] Compare ranking quality, latency, cost, privacy and explanation accuracy before recommending adoption. Keep eligibility rule-based and retain the deterministic fallback.
- [ ] Consider additional providers, notifications, salary analysis and a dashboard based on demonstrated user needs.
