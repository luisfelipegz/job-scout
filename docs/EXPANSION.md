# V-H1 discovery experiment

**V-H4 update.** SmartRecruiters is also available through [normal daily discovery](DAILY.md#smartrecruiters-in-production). The design notes below describe the historical pilot. The independent collector still uses private sidecar storage. Daily runs request fresh data and never import pilot scores or review IDs. An exact provider, board and posting ID already in production counts only once in expansion reports.

## Checkpoint 1 · audit before expansion

On 14 December the read-only snapshot had 3,662 last-seen postings from
71 employer boards. Greenhouse supplied 2,078, Ashby 1,019 and Lever 565.
All had zero recorded misses. This supports recent observation only.
The daily command uses provider normalization, registry scans, SQLite jobs,
discovery evidence, publication history, fit-v3 and priority. The Sheets
planner reads operational identities. No experiment should enter that path.

Existing overlapping tags cover 1,077 distinct jobs. Counts by tag are
346 modeling, 276 physics, 244 ML, 173 research, 126 instrumentation,
121 quantitative, 100 scientific software and 66 statistics.
Quantitative tags span 14 boards, supply 41 of 346 priority/review jobs
and 33 scores of at least 80. Instrumentation supplies 19 recommendations
and zero scores that high. Their respective scored means are 71.1 and 42.8.
Among all rows, finance occupies 3/6/18 of the first 10/20/50 by fit,
rising to 6/10/19 among recommendations. Priority gives 4/6/16 overall
and 4/8/20 among recommendations. Selection and scoring amplify concentration.
These observations cannot separate applicant alignment from vocabulary bias.
No repeated canonical URLs or explicit duplicate links were found, but 98
board/requisition groups repeat, including mismatched titles.

## Source decision matrix before implementation

|Source and evidence|Access decision|Coverage, quality and operating constraints|
|---|---|---|
|Greenhouse, Lever, Ashby|Existing public boards|Employer scoped, original links, date quality varies. Keep daily throttles.|
|[SmartRecruiters](https://developers.smartrecruiters.com/docs/endpoints) · [fields](https://developers.smartrecruiters.com/docs/objects)|Implement now|Public employer index and detail, US country filter, offset pagination, original link and active flag. Release can be a republication. Limit requests locally, honor throttling. Moderate maintenance.|
|[Adzuna](https://developer.adzuna.com/docs/search) · [terms](https://developer.adzuna.com/docs/terms_of_service)|Credentials missing|US keyword and area, numbered pages. Personal search permitted subject to account terms and quotas. Free evaluation tier, higher volumes may cost money. Snippets, redirect URLs, duplicates and index dates require verification. No redistribution.|
|[LinkedIn](https://learn.microsoft.com/en-us/linkedin/talent/job-postings/api/overview), [Indeed](https://docs.indeed.com/), [ZipRecruiter](https://www.ziprecruiter.com/marketplace/publisher_service_terms)|Manual links only|Posting, publisher or partner products do not establish approved general retrieval here. No partner contract, price or quota assumed.|
|[Google Jobs](https://developers.google.com/search/docs/appearance/structured-data/job-posting), [Wellfound](https://wellfound.com/terms)|Manual links only|Structured data is for publishers. Cloud Talent searches supplied inventory. No public index access established. No harvesting.|
|[USAJOBS](https://developer.usajobs.gov/general/quick-start)|Key required, deferred|Federal search has appointment restrictions. Prioritize lab operators.|
|[LLNL](https://jobs.smartrecruiters.com/LLNL/3743990017316847-accelerator-diagnostician-physicist-engineer), [Western Digital](https://jobs.smartrecruiters.com/westerndigital/744000165912169), [Bosch](https://jobs.smartrecruiters.com/boschgroup/744000166070129), [Harvard](https://jobs.smartrecruiters.com/harvarduniversity/3743990016725996-data-scientist), [AbbVie](https://jobs.smartrecruiters.com/AbbVie/3743990017138426)|Public US indexes verified|Test physics, devices, AI, university computing and statistics. Check each detail. No eligibility inference from organization.|
|Workday tenants, Applied Materials, [Lam](https://careers.lamresearch.com/), KLA, Intel, NVIDIA, AMD, ASML, Keysight and specialist society boards|Manual until authorized feed verified|Valuable device and research coverage. No blanket permission for internal career-site endpoints. Cost, limits, duplicates and yield unknown.|

Do not estimate duplicate rates or date quality from inaccessible services.
Use a private sidecar SQLite database with additive tables for request attempts,
page checkpoints, canonical identities and source observations. Production IDs
are immutable references. Experimental IDs live in a distinct namespace.
Rollback consists of disconnecting the sidecar. Never run a production migration.

## Checkpoint 2 · collection

Run from the project root in the existing virtual environment.

```sh
python -m job_scout expand
python -m job_scout expand --collect --shadow
python -m job_scout expand --day 2026-12-14 --shadow
```

Default mode performs offline analysis and writes private diagnostics only.
Collection is explicit. It requests US employer indexes, runs every category
locally across them, interleaves candidates and fetches public posting details.
It includes preferred metros within the national inventory. The additional
[Experian](https://jobs.smartrecruiters.com/Experian/744000154635349-data-scientist-contract-)
and [ServiceNow](https://jobs.smartrecruiters.com/ServiceNow/744000156860385-staff-applied-research-scientist)
indexes test statistics and ML coverage. An index is not an opening count.

Copy `examples/expansion.toml` and pass `--plan private/expansion.toml` to
adjust queries, budgets and company identifiers. Run one collector at a time.
Each retry consumes a daily request. Successful pages resume by UTC day,
provider and query. Previously unseen or least recently checked details come
first on later days. HTTP failures remain in attempts. Long backoffs stop
the provider for the run. Inspect the private health summary before rerunning
or interpreting an incomplete window. A later run can see a changed board.

Adzuna is disabled and mock-tested only. Before considering activation,
check account limits, permitted storage and display terms. Use environment
variables ADZUNA_APP_ID and ADZUNA_APP_KEY, never TOML. The search cycles
through nationwide and metro queries within budget. Credentials do not enter
the checkpoint keys. Redirects are never followed. For manually sourced links,
use private/h1/links.csv with id,company,title,url,location,description.
Use unique source IDs and only content you are permitted to retain.
Manual entries and unmatched aggregator results stay unverified.

## Checkpoint 3 · reconciliation

The operational database is opened read-only. The separate
`private/h1/sources.sqlite3` stores original records, timestamps, request
history, source identifiers, office evidence and diagnostic scores. An H
prefix in reports denotes a negative pilot ID. Positive IDs refer to the
existing jobs. The observation history supports first/last seen lookups.
Matching requires employer and normalized title plus original URL,
requisition or previously seen source identity. Conflicting requisitions
remain separate. Different descriptions across sources are held for review.
Production records are never merged or rewritten. A public active detail
confirms availability at retrieval time only. Timeouts do not close jobs.

Location aliases and the configured metro policy are evaluated per option.
A confirmed usable office takes precedence over unresolved alternatives.
Otherwise show the best possible US location with an explicit verification
state. Shared free-text conditions apply across offices unless structured
office evidence is available. Remote state limits require review.
These diagnostics have no effect on daily priority.

Optional private/h1/access.toml uses boolean fields citizen, resident, opt,
stem_approved and clearance. Omit unknowns. Supply only current evidence.
An employer mentioning sponsorship does not establish individual eligibility.
Evaluate export restrictions and exceptions manually. Confirm training,
employer participation and personal authorization independently using
[USCIS guidance](https://www.uscis.gov/working-in-the-united-states/stem-employment-pathways/nonimmigrant-pathways-for-stem-employment-in-the-united-states).
All statuses are preliminary screening signals.

## Checkpoints 4 and 5 · interpretation

New reports go to the dated private directory under `lifecycle/report.md`
and `lifecycle/report.json`. Normal runs leave earlier reports and review
worksheets untouched and generate no new grading tasks. New means distinct
from the production snapshot. First-observation counts additionally exclude
earlier pilot days. Replay uses current local records and preferences with
the selected day's cached source data. Keep the same inputs for comparisons.
The historical deterministic review used seed 713 across eight overlapping tags and
three score bands, under 50, 50–79.99, and at least 80. Existing worksheets
are preserved. The historical calibration dataset is separate.

Use the JSON distributions to audit employers, locations, missing fields,
filters, original dates, confidence, scores and queue composition.
The primary reporting tag prefers title evidence then longest evidence
then alphabetical order. Overlapping totals are nonadditive. Relevant means
fit-v3 priority or review above the configured relevance threshold.
Actionable further requires US location evidence, recent observation or
verification, no explicit access failure, no tracked application, and
no detected contracting or excessive leadership requirement. It can still
require manual verification. Strong means at least 80 technical points.
Diversification discounts repeated primary tags by three priority points
each up to twelve, applying the full discount below 70 fit. There are no
category quotas. The optional shadow path records B and C separately. The experimental `specialist_trial` field
records a single 20% discount for an explicit unverified specialty when
fit-v3 has no critical gap. This phrase-based experiment can miss synonyms
and multiline requirements. It never changes recommendations.
No component invokes Sheets, changes daily queues or submits applications.

### Pilot validation · 14 December 2026 UTC

The baseline boards were last observed at 08:26–08:29 UTC. Public API
collection at 17:23–17:32 UTC used 212 successful requests including 27
index pages and 185 details. Seven US indexes supplied 2,305 summary rows.
One index returned no matching candidate. Six supplied details. Running
the remaining pages after increasing the per-board cap reused the prior
149 responses. No paid service was used.

Eleven repeated observations resolved to five repeated-requisition groups.
Of 174 incremental identities, 173 had an active employer detail and one
had a closed detail. No original publication dates were established from
release timestamps. This is incremental coverage for a single day, with
no simultaneous recheck of the older inventory. Keep the pilot opt-in.
Before future daily adoption, evaluate the private sample, repeat across
different days, validate identity conflicts and define an explicit import
policy for production IDs. No Sheets fields are proposed for this pilot.

### Appointment preferences and independent review

Set `exclude_institutional_postdocs = true` under `[search]` to keep academic
and national laboratory postdoctoral appointments in audit only. Omitted
settings preserve previous behavior. The employer lists in the example search
file accept case-insensitive exact names, including aliases. They specify
institution type only. Industry postdocs and staff jobs follow normal screening.
Unclear fellowships, unknown postdoc employers and conflicting evidence get
a verification note. Numeric fit and priority remain independent.

Live searches, cached daily recommendations and pilot diagnostics share
the appointment check. A historical digest remains a snapshot. Any subsequent
Second Look selector should apply `appointment(job, search)` to archived jobs
before ranking and honor the exclude and verify outcomes.

To derive a blinded alternative from a saved pilot day, run
`python -m job_scout expand --day 2026-12-14 --preference-review`.
The command reads saved observations, the report and original worksheet.
It writes separate review.md, review.csv and exclusions.csv files inside the
day's preference-filtered directory. It retains unaffected entries, prefers
replacements in the same fit band with overlapping discovery tags and
shuffles deterministically. The scope of this replacement is the appointment
preference only. The two samples overlap and should not be counted as
independent observations of the same jobs.
