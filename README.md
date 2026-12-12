# Job Scout

Job Scout lists public openings from one Greenhouse job board in the terminal. It converts job descriptions to plain text and reports incomplete feeds. This first version has no database, ranking, Sheets integration or scheduled runs.

## Local setup

Use Python 3.12 or newer. From the repository root on macOS or Linux, run

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
python -m job_scout --help
```

On Windows use `.venv\Scripts\Activate.ps1` in PowerShell to activate the environment. For a runtime-only installation use `python -m pip install -e .`. The editable install makes subsequent source edits available immediately.

## Configure one board

```sh
mkdir -p private
cp -n examples/config.example.toml private/config.toml
```

Edit the ignored copy. The example is fictional and works with the mocked tests. Replace both the display name and board identifier before a live request.

```toml
[company]
name = "Example Capital"
provider = "greenhouse"
board_id = "examplecapital"
```

Use the public board identifier from the employer's Greenhouse board URL, such as the final segment in `https://job-boards.greenhouse.io/examplecapital`. Use only letters, digits, underscores and hyphens. No API key is needed.

## Responsible use

Check the [Greenhouse Job Board API documentation](https://docs.greenhouse.io/job-board.html) and the employer's terms before retrieving openings. Use only boards that permit your intended use. Respect attribution, retention and request limits. The public GET endpoint can be rate limited. No universal numeric quota is assumed.

Job Scout makes one read-only list request with descriptions per invocation. It uses a 10-second HTTPX timeout per network operation and retries once after a transport failure, HTTP 429 or selected server errors. It waits at least one second and honors numeric Retry-After values up to ten seconds. For longer delays, HTTP dates or invalid instructions it stops. Observe the provider's requested delay before rerunning. Access denial stops immediately.

Output identifies Greenhouse and links to original postings. Records live in memory only and are released on exit. Avoid redirecting output into shared logs. Remove any saved copies when no longer needed. Keep preferences and records under `private/`, credentials under `credentials/` and future secrets in environment variables or GitHub Actions secrets. Never commit these files or personal application records.

## Run

```sh
python -m job_scout --config private/config.toml
```

Example output from the synthetic fixture

```text
1. Research Engineer | Chicago
   https://example.org/jobs/42
Greenhouse | complete | received 1 | valid 1 | invalid 0
```

A complete board can contain zero openings. Partial results preserve valid jobs and report skipped records or inconsistent totals. A failed retrieval cannot establish how many jobs are open. Exit codes are 0 for complete, 1 for partial or failed, and 2 for invalid arguments or configuration.

The provider uses the posting ID within its board. It decodes HTML content, keeps missing fields unknown and uses only an explicit first publication timestamp for publication dates. Updates are tracked separately. Descriptions and timestamps are available in memory and omitted from the concise terminal view.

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
