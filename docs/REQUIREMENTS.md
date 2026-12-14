# Job Scout requirements

**Status** — Approved design. See the roadmap for implementation progress. The [roadmap](ROADMAP.md) defines delivery order and release checks.

## Purpose and scope

Job Scout will help a job seeker review public openings across employers, understand technical matches, and spot eligibility questions before applying. The local minimum viable product (MVP) ends with a ranked shortlist and persistent discovery history. Private Google Sheets output and unattended execution follow.

The portfolio should demonstrate provider integration, data normalization, reproducible ranking, testing, and reliable automation. The first release excludes automated applications, résumé submission, recruiter outreach, LinkedIn scraping, paid feeds, model training, dashboards, and integration with an existing application tracker.

## Functional requirements

Each row defines an observable acceptance condition. Verify these with synthetic fixtures unless a release check explicitly calls for a live service.

| ID | Capability | Acceptance condition |
| --- | --- | --- |
| FR-001 | Greenhouse | Retrieve a configured public board and normalize each opening. |
| FR-002 | Lever | Retrieve a configured public postings feed and normalize each opening. |
| FR-003 | Ashby | Retrieve a configured public board and normalize each opening. |
| FR-004 | Companies | Add or disable a company through configuration alone. Reject invalid provider and board combinations before fetching. |
| FR-005 | Criteria | Validate search criteria, hard constraints, weights and thresholds before execution. Identify invalid fields without logging values. |
| FR-006 | Normalization | All providers produce the same record shape. Missing optional values remain unknown. |
| FR-007 | Classification | Assign matching categories using configurable title and description rules. Allow multiple categories and an unclassified outcome. |
| FR-008 | Filtering | Apply inclusion and exclusion rules and explain exclusions. Missing optional data alone never causes a rejection. |
| FR-009 | Technical fit | Score and sort postings deterministically on a 0–100 scale when technical evidence exists. |
| FR-010 | Explanations | Report component contributions, matched and missing evidence, and scoring version. |
| FR-011 | Deduplication | Replaying an unchanged feed produces no new records. A changed posting keeps its identity. |
| FR-012 | History | Retain first discovery, last observation and change history across restarts. |
| FR-013 | Sheets output | Retrying an export updates the same discovery rows without accessing an application tracker. |
| FR-014 | Automation | Scheduled and manual runs use the same pipeline and retain history across fresh runners. |
| FR-015 | Reporting | Report counts by provider, new and changed records, eligibility outcomes, exports and failures without sensitive details. |
| FR-016 | Partial failure | A failed source leaves other sources usable. Flag incomplete runs and preserve affected history. |
| FR-017 | Eligibility | Evaluate each hard constraint independently and report eligible, ineligible or unknown with reasons. |
| FR-018 | Evaluation | Reproduce baseline metrics from a versioned labeled set and compare ranking methods under identical conditions. |

## Architecture and data flow

A Python command-line entry point coordinates these independently testable components.

1. **Configuration** validates company identifiers, search rules and private preferences.
2. **Provider adapters** isolate HTTP requests, pagination where applicable, and source-specific parsing. Each returns normalized records and a completeness signal.
3. **Discovery storage** identifies new, changed and unchanged postings before filtering. Preserve observations so updated preferences can rescore existing openings.
4. **Classification and filtering** identify target roles and apply explicit search exclusions.
5. **Eligibility and technical ranking** independently assess the same posting. The presentation layer groups results and sorts within groups.
6. **Output adapters** display the local shortlist or synchronize an optional discovery sheet from committed records.

Keep network, clock and storage dependencies outside scoring functions. A new provider should require an adapter and contract tests without changing the ranking rules.

### Normalized record

| Fields | Meaning |
| --- | --- |
| source, board_id, job_id | Stable composite identity within a provider and company board |
| company, title, url | Employer, position and original public link |
| location, workplace_type, department, description, published_at | Optional evidence, with timezone-aware dates normalized to UTC |
| discovered_at, last_seen_at, content_hash, discovery_status | Observation history and material change detection |
| categories, relevance_score, match_reasons, scoring_version | Derived technical assessment, recomputed when inputs change |
| eligibility, constraint_results | Separate overall decision and per-rule evidence, kept private |

Quarantine records without stable identity or required display fields and mark the feed incomplete. Flag likely cross-provider duplicates by canonical posting URL for review. Never merge distinct openings solely by title and employer.

## Search and assessment

Initial categories include quantitative research (Quantitative Researcher), machine learning (ML Engineer), data science (Data Scientist), and research engineering (Research Engineer). Allow configurable synonyms, companies, locations, workplace types, posting age, keywords, required and preferred skills, experience, and minimum score. Distinguish a preference from a mandatory rule explicitly.

### Eligibility

Evaluate work authorization, sponsorship needs and availability, permitted seniority, and other configured hard requirements such as mandatory location, licensing or minimum experience. Compare explicit posting evidence with user-supplied facts. Never infer authorization from nationality, name or location.

| Outcome | Decision rule | Default presentation |
| --- | --- | --- |
| Ineligible | At least one applicable constraint clearly fails | Exclude from the shortlist and retain the reason privately |
| Unknown | No failure, but at least one applicable constraint lacks evidence or has conflicting evidence | Keep visible in a separate review group |
| Eligible | All applicable constraints pass | Include in the eligible group |

Skip disabled rules. With no active rules, report UNKNOWN and explain that no checks ran. ELIGIBLE requires positive evidence for at least one active rule and no failed or unresolved checks. Record each rule's outcome and evidence. These labels describe configured checks only.

For example, if sponsorship is required and a posting says nothing about sponsorship, eligibility is unknown. An explicit refusal makes it ineligible. Neither outcome changes the technical score.

### Deterministic technical fit

Start with configurable weights of 40% for technical skills, 25% for role and category alignment, 20% for relevant project or domain experience, and 15% for preferred technical qualifications. This revises the original weights to remove location and hard constraints. Seniority and mandatory thresholds belong exclusively to eligibility.

For each component, divide matched configured criteria by assessable criteria using versioned matching rules. Omit unknown evidence from the denominator and report coverage. Normalize the weighted mean over available components to 0–100. If no weighted evidence exists, show **unscored** for review. Reject negative weights and all-zero configurations.

Apply the minimum score to scored results only. Within each eligibility group, sort by descending score, then stable composite identity. Show missing evidence alongside the score so a sparse match is easy to recognize.

### Ranking evaluation

Use 40 synthetic postings for reproducible regression checks. Keep synthetic grades distinct from human judgments. For subsequent private evaluation, sample real postings across the four categories, including irrelevant roles, ambiguous titles, sparse descriptions and conflicting constraints. Use fictional profiles. Assign human relevance labels from 0 (irrelevant) through 3 (strong match) independently of eligibility. Label each hard constraint separately and document borderline judgments.

Version the rubric, examples, profile, development and held-out splits, and baseline results. Keep near-duplicates in one split. Tune on development examples only. Evaluate technical ordering before eligibility filtering, placing unscored examples last for measurement.

- **Precision@10** measures the fraction of the first ten results labeled 2 or 3.
- **nDCG@10** measures how closely the top ten follow the ideal graded ordering, rewarding stronger matches near the top.
- Report unscored counts, a three-class eligibility confusion matrix and false exclusions of unknown cases separately.

Record per-profile results and averages. Treat small-sample differences as exploratory. Compare future semantic matching and LLM reranking on the same cases, including latency, cost, repeatability, privacy and explanation quality. Keep deterministic ranking as the fallback and hard constraints outside model control.

## Persistence and delivery

Use SQLite locally for transactional updates without a separate database service. Preserve first discovery, advance last seen on observation, and distinguish new, changed and unchanged records. Mark a missing job potentially closed only after repeated complete scans of its enabled board. Reappearance restores active status. Failed, partial or disabled scans never imply closure.

For GitHub Actions, use a private durable store independent of runner files, caches and workflow artifacts. The proposed backend is a managed relational database behind the same storage interface. Select it before enabling schedules. Require unique posting keys, transactional writes, serialized workflow runs, retry-safe updates and tested backup restoration. Fail safely if state cannot be loaded. Never silently initialize empty history on a connection error.

Commit observations and pending export records together. Acknowledge export only after successful synchronization. A later run must reconcile pending rows by stable key, including after a crash between writing a row and recording success.

Use a dedicated private Google spreadsheet for discovered opportunities. Export the stable key, discovery date, company, title, location, category, score, sanitized match reasons, URL and source. Keep unknown cases distinguishable without exporting sensitive constraint details. Validate the destination and expected headers before writing. Never read, modify or synchronize an existing application tracker, status fields or personal notes. Treat posting text as literal cell content.

## Privacy, operations and testing

| Boundary | Planned contents |
| --- | --- |
| Public repository | Documentation, fictional configuration under examples/, synthetic test and evaluation fixtures |
| Ignored private/ | Real company selections, preferences, eligibility facts, local history and any personal records kept outside the pipeline |
| Local .env and credentials/ | Environment variables, credential files and Sheets tokens |
| Hosted execution | GitHub Actions secrets for credentials and private configuration access, with minimal permissions |

Local feedback and manual application status changes stay in the private database. Job Scout does not submit applications or synchronize an external tracker.

Keep public examples independently usable with synthetic fixtures. Never commit private inputs or expose them in logs, test snapshots, artifacts or model prompts. Minimize retained source content and document retention and deletion procedures before enabling a provider.

Verify each source's terms, permitted use, attribution and rate limits before live retrieval. Use bounded timeouts, limited retries with backoff, provider retry guidance and request pacing. Stop on access denial. Never bypass access controls.

Use type hints, documented interfaces and reproducible setup instructions. Default automated tests run offline without secrets. Cover configuration, provider contracts, malformed responses, partial failures, classification, eligibility, scoring, storage migrations, export retries and end-to-end replay. Keep live checks opt-in and isolated from personal data.
