# Job Scout

Job Scout lists public openings from Greenhouse, Lever and Ashby boards in the terminal. It converts job descriptions to plain text and reports incomplete feeds. Version 0.3.0 adds optional rule-based classification, filtering and eligibility review. Results stay in provider order.

## Local setup

Use Python 3.12 or newer. From the repository root on macOS or Linux, run

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
python -m job_scout --help
```

On Windows use `.venv\Scripts\Activate.ps1` in PowerShell to activate the environment. For a runtime-only installation use `python -m pip install -e .`. The editable install makes subsequent source edits available immediately.

## Configure companies

Use a private TOML file. The [example](examples/config.example.toml) uses fictional boards for offline tests.

```sh
mkdir -p private
cp -n examples/config.example.toml private/config.toml
```

Replace the contents of the private copy with one entry per employer. For example, to try three public boards use the following settings.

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

No universal read quota is assumed. Requests run sequentially with one second between boards and pages and a ten-second timeout per network operation. Retry once for transport failures, HTTP 429 and selected server errors. Honor numeric Retry-After delays up to ten seconds and stop for longer, date-based or invalid instructions. Stop on access denial. Observe provider limits before rerunning.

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
