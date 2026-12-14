# Job Scout

Job Scout lists public openings from Greenhouse, Lever and Ashby boards in the terminal. It converts job descriptions to plain text and reports incomplete feeds. Version 0.2.0 has no database, ranking, Sheets integration or scheduled runs.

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

Set `enabled = false` to skip a board. At least one must remain enabled. A single legacy `[company]` table still works. Use only one format per file. Search filters and ranking settings belong to later phases.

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
