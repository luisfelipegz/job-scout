# Job Scout

Job Scout lists public openings from Greenhouse, Lever, Ashby and SmartRecruiters boards in the terminal. It converts job descriptions to plain text and reports incomplete feeds. Version 0.5.0 adds a manual local daily search, SQLite history and application tracking. Without a profile, jobs stay in provider order.

## Job Scout Web

Select **Applications** in the sidebar to browse your history, newest first.
Active and rejected applications appear side by side. Other stages appear
below when present. Expand a card to see the current stage, application date,
job links, CV used and location.

Search by company or position and combine **Stage**, **CV Used** and
**Location** filters. Stage matches the current stage. Column counts reflect
matches while the total includes all non-deleted applications. Select
**Clear Filters** to show the full list again.

Use **+ Add Application** to record an application you already submitted.
Save requires a company, position and submission date. If a similar record
exists, save again only to confirm a separate submission. Exact duplicates
are blocked.

Use **Edit** to correct company, position, location, job links (one per line),
submission date or CV. **Save Changes** keeps the same application ID and
stage history. A corrected application may move in the list or fall outside
the current filters.

Use **Edit Stage** to record a transition. **Application Progress** shows the
submission date and recorded changes in order. Transition dates use Chicago
time. Historical snapshots with no recorded transition show **Date unknown**.
Changing the submission date leaves transition timestamps intact.

To remove a record from the visible lists and counts, expand its card,
select **Delete**, then confirm **Delete Application**. The original record
stays in SQLite with a separate archive marker. Recovery is possible through
the database. There is no restore button.

Applications uses `private/web/applications.sqlite3`. A fresh checkout
requires a local copy of this private database to use the Applications page.
Changes stay local and leave Legacy and Google Sheets untouched.

In **Skills**, search, add, edit or hide skills. Web saves changes privately
and reads the original Legacy inventory without editing it.

In **Job Discovery**, use **Discover More Jobs** to search configured boards.
Fit-v3 selects leads and assigns Priority or Review. The active neural model
helps order leads within each queue. Missing predictions preserve their
positions. Use **My Feedback** to record a fit rating and optional explanation.

**Retrain Neural Network** runs separately. It uses approved historical grades,
eligible explicit Web ratings, current Skills and verified project evidence.
Review the grouped validation results before selecting **Activate New Model**.
The next discovery uses the selected model. **Roll Back Model** restores
the previous version. See [training data](docs/TRAINING_DATASET.md) for details.
These workflows require private local data and model artifacts. The neural
worker uses `/opt/anaconda3/bin/python3` with NumPy, scikit-learn and threadpoolctl.

For a fresh checkout, run these commands once from the repository root with
Python 3.12 or newer. Skip this step if the web environment is already installed.

```sh
python3 -m venv .venv-web
.venv-web/bin/python -m pip install streamlit==1.68.0
```

To launch from Terminal on macOS, use the following commands. Adjust the
directory if you cloned the project elsewhere.

```sh
cd ~/Documents/job-scout
.venv-web/bin/python -m streamlit run app.py --server.port=8501
```

Keep Terminal open while using [Job Scout Web](http://127.0.0.1:8501/).
If the browser doesn't open automatically, follow that link. Press **Control+C**
in Terminal to stop the server. Repeat the launch commands to restart it.

## Local setup

Use Python 3.12 or newer. From the repository root on macOS or Linux, run

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
python -m job_scout --help
```

On Windows use `.venv\Scripts\Activate.ps1` in PowerShell to activate the environment. For a runtime-only installation use `python -m pip install -e .`. The editable install makes subsequent source edits available immediately.

## Daily pilot

Use `python -m job_scout daily --current` for the full cached shortlist. [Apply ASAP](docs/DAILY.md#publication-dates-and-apply-asap) highlights strong matches with credible original publication dates within 72 hours. Applications remain manual.

With your three private configuration files in place, run from the repository root.

```sh
python -m job_scout daily
python -m job_scout daily --last
```

The first command retrieves enabled boards, updates private SQLite history and prints both fit-v3 queues. The second replays the most recent live digest offline. See the [pilot guide and fictional digest](docs/DAILY.md) for setup, tracking, backups and failure handling.

## Optional Google Sheets tracker

See [desktop OAuth setup and the read-only preview](docs/SHEETS.md). The leads queue is separate from actual submissions. The first sync and every application addition or link require explicit approval. The live pilot verified lead IDs, historical records and repeat synchronization.

## Configure companies

Use a private TOML file. The [example](examples/config.example.toml) uses fictional boards for offline tests.

```sh
mkdir -p private
cp -n examples/config.example.toml private/config.toml
```

Replace the contents of the private copy with one entry per employer. For example, to try public boards use the following settings.

```toml
[[companies]]
name = "Greenhouse"
provider = "greenhouse"
board_id = "greenhouse"

[[companies]]
name = "Zoox"
provider = "lever"
board_id = "zoox"

[[companies]]
name = "Ashby"
provider = "ashby"
board_id = "ashby"
enabled = true

[[companies]]
name = "SmartRecruiters"
provider = "smartrecruiters"
board_id = "SmartRecruiters"
enabled = false
```

Use the board slug from the employer's hosted careers URL, preserving case. Enter letters, digits, underscores or hyphens only. Check the provider and slug with the employer. Local validation checks syntax, supported providers and duplicate provider/board pairs before any request. Only the remote service can confirm that a board exists.

Set `enabled = false` to skip a board. At least one must remain enabled. A single legacy `[company]` table still works. Use only one format per file. Supply optional search rules in a separate file.

## Source policy and limits

Review each employer's terms and provider documentation before running. Use permitted public lists only, respect reuse and attribution requirements, and follow links to the employer's original posting. Job Scout reads public GET endpoints without credentials. It never submits applications.

| Provider | Hosted board | Retrieval |
| --- | --- | --- |
| [Greenhouse](https://docs.greenhouse.io/job-board.html) | job-boards.greenhouse.io | One list request with HTML content. Update timestamps never stand in for publication dates. |
| [Lever](https://github.com/lever/postings-api) | jobs.lever.co | Global API only. Request 100 jobs at a time using skip and limit. Stop on a short page. A repeated page or the 100-page safety cap flags an incomplete result. Creation time is not a publication date. |
| [Ashby](https://developers.ashbyhq.com/docs/public-job-posting-api) | jobs.ashbyhq.com | One board request. Exclude unlisted roles before counting. Require explicit listing status and use the last published timestamp when supplied. |
| [SmartRecruiters](https://developers.smartrecruiters.com/docs/endpoints) | jobs.smartrecruiters.com | US public index, then active details selected across eight career areas. Counts cover the selected scope. Release dates may reflect reposting. |

No universal read quota is assumed. The standalone search runs sequentially with one second between boards and Lever pages, 0.65 seconds between SmartRecruiters requests and a ten-second timeout per network operation. The daily pilot uses [bounded provider concurrency and resumable board checkpoints](docs/DAILY.md#discovery-and-source-monitoring). Standalone searches retry once for transport failures, HTTP 429 and selected server errors. Honor numeric Retry-After delays up to ten seconds and stop for longer, date-based or invalid instructions. Stop on access denial. Observe provider limits before rerunning.

Job data stays in memory until exit. Avoid saving terminal output to shared logs. Delete saved copies when no longer needed. Keep private preferences and records under `private/`, credentials in `credentials/` and future secrets in environment variables or GitHub Actions secrets.

## Run

```sh
python -m job_scout --config private/config.toml
```

Each board prints its company, provider, titles, locations, original URLs and counts. A complete empty board has zero postings. Partial boards retain usable postings after malformed records or interrupted pagination. A failed board has no reliable result. The next board still runs. The final count includes valid postings across all boards without cross-board deduplication.

Exit codes are 0 for all complete, 1 for any incomplete board and 2 for invalid arguments or configuration. Errors go to standard error. Descriptions are normalized in memory and omitted from terminal output.

## Search and eligibility review

With the board file above, copy the [fictional preferences](examples/search.example.toml) to an ignored path. Edit the copy to choose your own constraints. The sponsorship example is illustrative.

```sh
cp -n examples/search.example.toml private/search.toml
python -m job_scout --config private/config.toml --search private/search.toml
```

Append `--all` to inspect the reasons for filtered jobs. Omit `--search` for the original unfiltered list. These are separate live runs. Keep output private because explanations can reveal preferences. Never commit personal settings or terminal captures.

### Relevance rules

- `search.categories` accepts any combination of `quantitative_research`, `machine_learning`, `data_science` and `research_engineering`. An empty list accepts all categories. A posting can match several.
- The classifier uses role phrases or a combination of subject and method in the description. Description-only ML labels require nearby action and technical evidence in one sentence. A framework in a skills list plus an unrelated ML reference is insufficient. A generic word like “research” alone is insufficient. Some nontechnical titles are suppressed to reduce incidental matches. Add specific title phrases under `[synonyms]` using category names as keys.
- `search.include` requires any listed phrase in the title or description. Exclusions take precedence. Matching is case-insensitive with word boundaries and normalized spaces and hyphens. Use separate entries for `intern` and `internship`. Neither matches `internal`.
- Use `exclude_titles = ["intern", "internship", "manager", "director", "head of"]` under `[search]` to omit these titles. These are literal phrases, so a manager filter also catches product managers. Add `exclude_student_only = true` to skip student worker titles and common explicit enrollment requirements. Both settings are optional.
- `search.exclude` scans titles and descriptions, including boilerplate. To protect existing searches, the standalone labels intern, internship, student and manager (including regular plurals) apply only to titles. Mentoring interns or listing past internship experience will not trigger those labels.
- Missing descriptions keep uncertain inclusion matches and unclassified technical titles visible. Other nonmatching roles can still be filtered by category. Review false exclusions with `--all`.

### Hard checks

All fields in `[eligibility]` are optional. Omit a field to disable its check. Empty lists impose no constraints.

| Field | Meaning |
| --- | --- |
| `needs_sponsorship` | Enable with true. Look for explicit offers or refusals. Silence, conditional wording and conflicting policies require review. |
| `has_work_authorization` | Boolean fact for the applicable jurisdiction. Compare against explicit requirements or waivers. Omit for a mixed-jurisdiction search and assess separately. No inference from employer, nationality or location. |
| `experience_years` | Nonnegative whole years available. Compare with a recognized minimum. Multiple or optional minima can remain uncertain. |
| `seniority` | Allowed title levels from intern, junior, mid, senior, staff, principal, lead, manager and director. Multiple levels require review. |
| `locations` | Allowed literal place phrases. Check the location field and common mandatory residence statements. Remote by itself leaves residence unresolved. |
| `workplaces` | Allowed values are remote, hybrid and on-site. Check provider metadata and location labels. |
| `required_phrases` | Require evidence of every listed phrase in the description. Absence is unknown. This tests wording only, never possession of a credential. |

**Interpretation** — These are English-language screening heuristics for manual review. They do not establish legal eligibility. Wording, negation, geographic aliases, location-specific policies and alternate qualifications can defeat the rules.

- **ELIGIBLE** means every active check has supporting evidence.
- **INELIGIBLE** means at least one configured check failed, even if another is unknown.
- **UNKNOWN** means evidence is insufficient or contradictory, or no checks ran. Matching jobs stay visible as REVIEW unless `search.exclude_unknown = true`.

The terminal labels title and location heuristics separately from posting statements. Classifications never change eligibility. Relevance filters can independently exclude a job of any status. Retrieved counts valid normalized postings. Retained includes review cases. Filtered out counts excluded records once, even if several rules matched. The review count includes only retained unknowns. These decisions do not affect retrieval exit codes.

## Rank by technical fit

Start from the [fictional profile](examples/profile.example.toml). Keep your actual profile in the ignored private directory. Edit the copy before interpreting results.

```sh
mkdir -p private
cp -n examples/profile.example.toml private/profile.toml
python -m job_scout --config private/config.toml --search private/search.toml \
  --profile private/profile.toml --details
```

The profile stays local. Only board requests go to providers. Explanations can reveal skills, gaps and preferences, so avoid publishing terminal output.

| Profile setting | How to configure it |
| --- | --- |
| skills | One TOML key per skill with proficiency basic, working, advanced or expert. Quote keys containing punctuation such as "c++" |
| background | Use short posting phrases under research, computing, professional and projects. Their union represents experience. Add academic and technical credentials under qualifications |
| preferences | Target categories and preferred responsibilities. These affect technical fit. Search settings control inclusion |
| weights | Defaults are skills 40, role 25, experience 20 and qualifications 15. Each value must be 0–100 with at least one positive weight. Omitted weights retain their defaults |
| ranking.minimum_score | Optional cutoff from 0 to 100, default 0. Unscored postings stay available for review |
| eligibility | Optional experience_years and seniority apply only to eligibility. Search-file years and nonempty level lists override profile values |

**Reading the output.** The CLI combines boards and orders each eligibility group by descending technical fit, then provider, board and posting ID. Eligible jobs come first, then unknowns for review. Unscored jobs come last within their group. Use `--all` to append excluded jobs. A missing sponsorship statement never lowers the technical score.

- `--profile` enables scoring. Without `--search`, there are no category filters. Profile eligibility settings still apply.
- `--details` adds the scorer version, component scores, contributions, matches, potential gaps and unverified evidence.
- `--borderline` with search categories admits unclassified roles with relevant signals such as statistical simulation, model evaluation or computational research. It does not override keyword exclusions, hard eligibility failures or score thresholds. Omit the flag for strict Phase III category filtering.

### How fit-v1 works

Each component measures the percentage of distinct assessable posting criteria that match the profile. Matching uses the [versioned vocabulary](src/job_scout/ranking.py) and profile phrases. Repeated mentions earn no extra credit. Explicit proficiency wording can identify a skill gap. Role fit combines categories and responsibility phrases. Preferred credentials count in the qualification component. Required credentials are marked for separate verification. Technical skills are labeled required, preferred or mentioned from nearby wording and count once regardless of emphasis.

An absent profile section or missing posting evidence leaves that component unknown. A recognized criterion absent from a populated section is a potential gap in the documented profile. It does not establish that the person lacks the skill. Only components with evidence contribute to the weighted mean. Coverage is the fraction of configured weight assessed. A lone unqualified keyword is insufficient. If no weighted evidence remains, the result is unscored.

A technical score is a relevance heuristic, never an interview or offer probability. A title-only category match can still earn a high score at low coverage. Check the breakdown, especially for sparse ads, alternate degrees, company boilerplate, negation and unfamiliar terminology.

### Phase IV-D priority and review queues

```bash
python -m job_scout --config private/config.toml --profile private/profile.toml \
  --search private/search.toml --borderline --view priority --details
```

Use `--view review` for the separate worth-reviewing queue. Both queues use fit-v3. Use `--view audit --v3` to inspect all decisions, or `--view technical --v3` for technical ordering independent of practical constraints. Each invocation retrieves boards again.

Priority requires positive US and career-stage evidence, minimum application priority, at least 65% technical component coverage and at least 70 technical points by default. Set `strong_score` in the optional priority policy to override 70. Unresolved stage, location or borderline evidence goes to review if technically relevant. Hard search exclusions, negative practical signals, critical gaps and below-threshold jobs remain visible in audit. An employer's sponsorship policy alone cannot verify individual authorization. Unknown sponsorship can appear in either queue.

Fit-v3 starts with fit-v2 and the same profile weights. Specific unverified expertise tied to a requirement or core task discounts technical contributions once by a factor of 0.60 and application priority by another factor of 0.25. These heuristic factors are independent of the number of aliases matched. Inspect the quoted evidence in audit. A gap means the profile did not establish the qualification. Title alone is insufficient. English-language rules can miss or misinterpret exceptions, alternatives and specialized terminology.

### Phase IV-B views

The four views below default to fit-v2. Without a view the original fit-v1 path is unchanged.

```bash
python -m job_scout --config private/config.toml --search private/search.toml \
  --profile private/profile.toml --borderline --view application --details
```

| View | Contents |
| --- | --- |
| technical | Every posting by technical fit, including filtered rows. Ties use coverage, evidence count and ID. |
| application | Retained jobs above both cutoffs, by application priority |
| unsuitable | Technically relevant rows outside the shortlist, with search and suitability explanations |
| audit | All valid postings in retrieval order, including unscored and rejected rows |

Use `--priority examples/priority.example.toml` to specify the defaults explicitly. Copy the example to an ignored file under `private/` for overrides. The policy models an early-career US search. For profiles in the project’s `private/` folder, daily and live ranked views automatically load a sibling `priority.toml` unless an explicit policy is supplied. See [configurable metro tiers](docs/DAILY.md#optional-local-geography-policy). Set `research_years` only if verified. The professional, advanced responsibility and leadership thresholds are soft preferences, independent of hard search constraints. A title alone can trigger review. Explicit doctoral pathways can support a positive assessment. Numeric requirements with unclear experience type stay open for review.

Application priority multiplies fit by geographic, seniority and work-authorization factors. By default US locations receive 1, known international locations 0.10 and uncertain locations 0.40. Remote work needs explicit US location evidence. Geography uses a limited English-language location vocabulary. Excessive responsibility receives 0.15 and ambiguous experience 0.70. Unknown work authorization receives 0.85 and remains reviewable. Explicit ineligibility blocks the shortlist. The default cutoffs are 45 technical and 25 application points. Review the individual signals before applying. Existing search filters still govern the application view, including any explicit title exclusions. Search eligibility can include additional hard constraints beyond the separate authorization signal.

All views operate on the current retrieval. To retain a private audit snapshot, redirect the audit view to a file under `private/`. No database or scheduled job is required.

### Evaluate ranking offline

```sh
python -m job_scout.evaluation --profile examples/profile.example.toml \
  --search examples/search.example.toml --labels evaluation/synthetic-v1.csv
```

The supplied examples are synthetic regression fixtures. See the [evaluation guide](docs/EVALUATION.md) for Precision@10, nDCG@10, baseline comparisons, error analysis and the private human-label workflow using `private/relevance_labels.csv`.

## Offline verification

After installing development dependencies, run

```sh
pytest
ruff check .
ruff format --check .
mypy src tests
```

Tests use synthetic responses and require no credentials or network. The CLI command above is the separate opt-in live check.

See the [requirements](docs/REQUIREMENTS.md) and [roadmap](docs/ROADMAP.md) for later phases.

### Offline ranking diagnostics

With the private review archive and local pilot database available, run
`python -m job_scout eval validate` followed by `python -m job_scout eval baseline`.
See [the calibration guide](docs/CALIBRATION.md) for snapshot import, explanations,
metrics and opt-in comparisons. Daily discovery never uses these experiments.

### Multi-source discovery pilot

Run `python -m job_scout expand` for an offline comparison or explicitly use
`python -m job_scout expand --collect --shadow` to fetch public US employer
postings and compare experimental scores privately. See the
[discovery guide](docs/EXPANSION.md) for source access, limits, reports and
the isolated review workflow.

### Feedback and Second Look

Daily discovery keeps a local history of evaluations and decisions. The first
run after upgrading imports existing snapshots and refreshes changed rules.
Use `python -m job_scout daily --rescore` to do that offline. Later runs reuse
unchanged assessments. No grading exercise is required.

```bash
python -m job_scout track 42 --feedback skipped --reason timing
python -m job_scout history 42 --details
python -m job_scout history --feedback-summary
python -m job_scout second-look
```

Use a local posting ID. Feedback choices include `interested`, `skipped`,
`revisit`, `not_qualified`, `not_interested` and the older `dismissed`.
Optional reasons include technical, seniority, eligibility, timing, preference
and other. A skip without a reason remains unspecified. Use `--feedback unseen`
to explicitly reset the current decision. Record actual submissions separately
with `--application applied` or the existing Sheets application workflow.

Daily alerts group verified identities and suppress tracked jobs. Second Look
compares current evidence against the decision snapshot. Examples include
removal of an authorization barrier, resolution of a required gap or a ten-point
fit gain. Paused jobs can also return after a twelve-point priority gain or
promotion under new settings. Preference rejections stay quiet. An invitation
appears once per decision, remains inspectable while justified and never
changes a decision or application.

The local SQLite evaluations table stores model and rule versions, content
and settings fingerprints, evidence, queue and change reasons. Bump
`lifecycle.RULES` when changing assessment logic. Legacy snapshots use the
last observation time as a proxy. Earlier events remain intact. The pilot
keeps its own observation IDs and reports outside production tracking.

Sheets uses the existing Revisit status for skips and Dismissed for explicit
rejections. Reasons and Second Look stay local. Conflicting edits require
reconciliation. Check `python -m job_scout sheets sync --dry-run` before sync.

### Passive monitoring

A completed `python -m job_scout daily` adds a short summary of the active
recommendations to the digest. The individual listings below it are changes
since discovery last ran. Use these offline views at any time.

```bash
python -m job_scout daily --monitor
python -m job_scout daily --current
python -m job_scout history --tracked
```

The monitor shows the leading priority jobs, authorization checks, employer
share, overlapping career tags, score bands, application counts, decision
reasons and Second Look outcomes. Use `history ID --details` for evidence and
`--current` for the complete list with links. A missing decision stays unknown.
A tracker rejection describes an application stage, not a technical grade.

Each complete daily run stores a private SQLite snapshot. Stability measures
intersection over union of active posting groups, with queue changes reported
separately. Offline inspections, rescoring and incomplete scans do not set a
baseline. Second Look counts the first later recorded decision per announced
invitation. A subsequent action does not establish what caused it.

Use [tracker reconciliation](docs/SHEETS.md#historical-application-reconciliation)
to keep previously submitted jobs out of recommendations without changing the
workbook. No grading task is needed. For an optional offline comparison using
the recovered H1 archive, run
`python -m job_scout eval compare --dataset h1 --labels PATH_TO_HISTORICAL_HUMAN_CSV`.
The comparison validates archived IDs, titles, companies and URLs. It uses
only technical evidence grades, retains technically graded ineligible jobs
and excludes blank technical evidence. It compares fit-v3 with experimental D
on the same pool. Precision uses grades 2 and 3. Categories overlap and need
at least five examples and two grades for a diagnostic. This previously
inspected sample cannot establish independent performance.

### Prepare personalized ranking data

Continue using `track` and the existing application workflow. No extra ratings
are needed. When you want a local readiness check, run:

```bash
python -m job_scout eval passive
```

This offline command rebuilds the private event log, training split, later
holdout and baseline report in `private/passive/`. It never trains or promotes
a model. See [passive feedback](docs/PASSIVE.md) for label rules, exclusions
and safeguards.

### Offline skill demand

Run `python -m job_scout skills demand --top 30` after daily discovery.
Use `python -m job_scout skills explain pytorch` to inspect stored evidence.
See [Phase VI usage and roadmap](docs/SKILLS.md) for private reporting,
coverage limits and employer-balanced statistics.

### Private skill inventory

Use `python -m job_scout skills refresh` to initialize or refresh the private inventory.
Run `python -m job_scout skills review --edit --top 5` to review a few skills at a time.
See [VI-B setup and evidence rules](docs/SKILLS.md#vi-b--personal-inventory).

### Reproduce a discovery review

Run from the project root in the activated environment. The first command refreshes
local discovery. Check that optional Sheets synchronization is disabled before a
local-only run. The remaining commands inspect the local portfolio.

```sh
python -m job_scout daily
python -m job_scout daily --monitor
python -m job_scout second-look
python -m job_scout skills demand --top 30
```

Use the exact public board identifier. Ashby supports dotted names such as
`example.ai`. Geographic preferences affect priority. Do not restrict the employer
feed to a fixed list of metros. SmartRecruiters detail sampling remains bounded.

For an existing private refresh bundle, skip discovery and replay its frozen inputs.
Replace YYYYMMDD with the bundle date.

```sh
python private/refresh-YYYYMMDD/replay.py
```

The private recipe rebuilds the discovery, reconciliation, geographic coverage,
score comparison, skills analysis, study roadmap, jobs digest and Sheets diff
reports in that directory. It also recreates the derived feedback and external
lead exports. Keep manual corrections in separate source files. The recipe,
snapshots and editorial selections are private and unavailable in a fresh clone.
See [skills diagnostics](docs/SKILLS.md) for interpretation. A snapshot diff
cannot authorize writes. Refresh the official `python -m job_scout sheets sync --dry-run`
and resolve ambiguous matches before requesting approval.

### Expand employer discovery

Use the [employer discovery guide](docs/EMPLOYER_DISCOVERY.md) to import public
directory links and authorized alert exports, validate feeds, review holds and
enroll new employers. Supported public sources include Workable and Recruitee XML.
For a local scheduled refresh use `python -m job_scout daily --due` and review
`python -m job_scout daily --monitor`. Sheets synchronization remains separate.

### LinkedIn and Handshake referrals

Run `python -m job_scout market` before daily discovery to import authenticated
mail alerts and check public employer feeds. See [Marketplace setup](docs/MARKET.md)
for Gmail, permissions, search coverage, private reports and the handoff to the
reviewed employer registry. This command never signs into either marketplace or
writes to the tracker.
