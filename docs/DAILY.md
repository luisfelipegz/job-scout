# Local daily pilot

Run manually from the same project root each day. Use Python 3.12+ with SQLite 3.35+ and the existing virtual environment. SQLite is part of Python's standard library. No server, scheduler or connected spreadsheet is needed.

## First search

The default files are `private/config.toml` (employers), `private/profile.toml` (technical profile) and `private/search.toml` (preferences). Existing users can keep these files. For a fresh installation, see the [setup guide](../README.md) and replace fictional board identifiers before retrieval. Optional overrides are `--config`, `--profile`, `--search` and `--priority`.

```sh
source .venv/bin/activate
python -m job_scout daily
```

The first successful scan treats all observed postings as new, regardless of publication date. Each enabled board is fetched once through its existing adapter, including normal pagination and retries. Progress goes to the interactive terminal. The run stores all valid jobs, including audit-only results. It uses the existing fit-v3 technical and priority functions with borderline review enabled. Unknown authorization remains visible.

## Optional local geography policy

When the profile is in the project’s `private/` directory, daily and live ranked views automatically load `private/priority.toml` if present. An explicit `--priority PATH` takes precedence. Historical diagnostic commands require an explicit policy override. See the commented geography block in [the fictional policy](../examples/priority.example.toml). Keep the `[priority]` heading, even when using default values.

List cities and suburbs by two-letter state code in `[geography.preferred]` and `[geography.less_preferred]`. These lists use local aliases, not distance calculations. When several work sites are offered, the highest applicable US tier wins. An explicitly named US location outside the lists receives the other-US multiplier. Unknown locations require review. International jobs retain the international multiplier and remain in audit. With no geography block the historical policy remains available.

Remote work needs explicit US evidence to receive full priority. Recognized state, residence or time-zone restrictions require review because a metro preference cannot establish residency. Check the employer's original text before applying. Location factors change application priority only. They can change queue membership when the practical threshold or geographic evidence changes.

After editing the policy, run `python -m job_scout daily --rescore`. This updates current assessments without advancing last-seen dates. The last live digest remains a historical snapshot.

## Recruiting cohorts and seniority

An optional integer `graduation_year` under `[priority]` lets the pilot compare a completed degree with a stated recruitment window. An incompatible year moves the job to audit. If the year is unknown or months matter, verify the dates manually. A start date or completion deadline alone does not establish a graduation window. With `exclude_student_only = true` in the search configuration, explicit active enrollment or degree pursuit triggers audit. Ambiguous postdoctoral paths stay open for review. Advanced research leadership requires evidence of actual scope and mentoring beyond a title. These checks affect application suitability independently of work authorization and technical fit.

## Example digest

This example uses two fictional postings from a mocked board. Both require the same technical skills. The second has an unresolved experience requirement.

```text
Job Scout | daily #1 | 2026-12-14T15:00:00+00:00 | fit-v3
Boards 1 | incomplete 0
new 2 | changed 0 | reopened 0 | unchanged 0 | rescored 0 | possibly closed 0 | duplicate rows 0 | tracked 0
[new] means newly discovered. Publication age uses employer evidence only.

Apply ASAP (1)
#1 [new] Example Lab | Research Scientist | Boston, MA
  Fit 92.5 | priority 78.62 | authorization UNKNOWN
  Published 2026-12-14T09:00:00+00:00 | age 6.0h | Greenhouse first_published | confidence high | freshness urgent | Strong priority match published within 72h | ordering bonus +5
  Geography ×1 — US work location listed
  Strong technical evidence and positive location and career signals
  https://example.org/jobs/1

Priority applications (0)

Worth reviewing (1)
#2 [new] Example Lab | Applied Scientist | Boston, MA
  Fit 92.5 | priority 55.04 | authorization UNKNOWN
  Original publication uncertain | unavailable | confidence unknown | ordering bonus +0
  Geography ×1 — US work location listed
  Confirm qualifying years and whether doctoral work counts
  https://example.org/jobs/2
```

## Follow up offline

Replace the example numbers below with local IDs printed by your own digest. No command submits an application. Record an application only after applying yourself.

```sh
python -m job_scout daily --last
python -m job_scout history --queue priority
python -m job_scout history --queue review
python -m job_scout history 2 --details
python -m job_scout track 2 --feedback revisit --note "Confirm experience requirement"
python -m job_scout track 1 --feedback interested
python -m job_scout track 1 --application applied
python -m job_scout history --tracked
```

Feedback can be `unseen`, `interested`, `dismissed` or `revisit`. Application status can be `none`, `applied`, `interview`, `offer`, `rejected`, `withdrawn` or `accepted`. The two fields update independently. Notes alone do not change either field. Shell history may retain arguments, so avoid sensitive details in notes.

Any feedback other than unseen or application status other than none keeps that job out of the recommendation queues. Changes and reopenings of tracked jobs appear separately unless dismissed. History includes previously observed jobs even after a board is disabled. Use `history --queue audit` for unsuitable or unscored results. Use `history ID` to inspect the timeline and `--details` to include the current description and scoring evidence.

## Repeated runs

- Identity uses provider, board and external posting ID. Identical titles can represent different openings. For the same registered employer across boards, a matching explicit requisition ID or canonical posting URL links records. Meaningful query IDs and conflicting requisitions keep postings separate. Each linked group gets at most one recommendation, suppressed if any member has feedback or an application. Original rows and their independent histories remain intact.
- Only new, materially changed, reopened or newly reclassified recommendations appear in a normal digest. A timestamp-only update, whitespace change or common URL tracking parameter does not trigger a fresh recommendation. A settings fingerprint invalidates cached assessments. The tracked count covers suppressed reassessments.
- Run `python -m job_scout daily --rescore` to recompute the full untracked shortlist from enabled boards' last observed active postings offline. This explicit replay can show unchanged recommendations. It skips missing jobs and never advances observation dates or closure counts.
- Two complete scans missing the same posting mark it possibly closed. A later observation reopens it. Failed, partial and disabled boards cannot increment misses. Valid observations from a partial response are retained. Invalid records are skipped and counted.
- Exit 0 indicates success. Exit 1 indicates incomplete retrieval with available data saved. Check the warnings before retrying. Configuration or database errors stop the run. An interrupted transaction rolls back. The digest is printed after commit and can be replayed with `daily --last`.

## Privacy, backup and retention

Only the daily pilot creates `private/job-scout.sqlite3`. It is Git-ignored, created owner-only on POSIX and **not encrypted**. It contains posting snapshots, scores, assessment evidence, run summaries, notes and application history. Keep the directory, digest and backups private. Do not put credentials in tracking notes.

Schema version 1 initializes a new database. Unknown versions and unreadable history fail closed. A local POSIX advisory lease serializes pilot commands. Separate transactions cover registry import, each board and digest completion. Retrieval and scoring run outside write transactions. Wait for it to finish before running another pilot command. For a backup, close Job Scout and copy the database to a protected local backup directory with owner-only permissions. Restore with the app closed. Do not overwrite a working database without a verified backup. Removing the database and any private backups after closing the app deletes the local history. The next daily run starts fresh. No automatic expiry is configured.

For the first seven days, check both queues, record useful leads, and watch for repeated suggestions or board failures. Prioritize real application decisions over additional labeling.


## Discovery and source monitoring

```sh
python -m job_scout registry
python -m job_scout registry --coverage
python -m job_scout history 1 --details
```

Daily assessment records overlapping discovery evidence in decision notes. A technical role with a specific title signal or concrete task can clear the missing-category exclusion. All other search constraints and fit-v3 thresholds still apply. A posting needs no discovery tag to qualify through the existing classifier. Historical evaluation and the standalone strict search retain their original rules.

Coverage counts active observations by tag, including audit rows. Counts overlap and can include previously enabled sources. Inspect the underlying description for context. Employer introductions and vague descriptions can still lead to mistakes.

The existing TOML remains the enabled board list. Optional `aliases` and `areas` arrays within a company table seed registry metadata. Use the official name consistently across boards. Only associate aliases after checking ownership. For example, a fictional lab might specify

```toml
aliases = ["Example Research Institute"]
areas = ["physics", "modeling", "scientific_software"]
```

Other area keys are `quantitative`, `statistics`, `ml`, `research` and `instrumentation`. Declared and observed areas accumulate independently of ranking. The registry records a hosted careers root only when the provider host, board path and posting ID match an HTTPS posting in the feed. This checks provider provenance. Employer ownership and permission to ingest a future source still need separate review. Only active public board sources are fetched. Disable a company with `enabled = false` in TOML. Existing health and history remain available. Registry restrictions can also pause sources with a non-active status or non-public access. Free-text restrictions describe the decision and have no executable effect.

The worker pool allows four simultaneous boards at most and one per provider. Daily request starts are spaced at least one second apart for Greenhouse and Ashby and 1.5 seconds for Lever. This includes pagination. Daily retries transient failures twice with exponential backoff and jitter. Long or invalid Retry-After instructions on HTTP 429 or 503 defer that provider for the rest of the run. Respect any outstanding provider cooldown before starting another run.

Rerun the same command after interruption. Completed boards and their digest entries are checkpointed together. An interrupted board restarts from its first page. A completed partial or failed scan is reported and retried on the next full run. Changed settings or run mode finalize the interrupted digest separately and start a fresh pass. The local lock file may remain after exit. The OS releases the lease automatically.

## Expanding employer coverage

V-E2 used the existing Greenhouse, Lever and Ashby adapters. The employer list, careers links, live posting counts and recommendations stay in private local storage. A fresh checkout uses the boards you configure.

1. Back up the database and configuration with Job Scout closed. Run a live baseline and save the digest and registry coverage privately.
2. Verify the employer or hosted careers page, public API access and a current job title and application link. Skip inaccessible, empty or incomplete boards. Use only permitted sources.
3. Append a company table for each approved employer to the private configuration. Put its primary area first in the optional `areas` list. Count the employer once for planning. In this pilot each of the eight areas gained five employers.
4. Run `python -m job_scout daily` and check both `registry` and `registry --coverage`. Compare source keys and canonical application URLs against the baseline. Distinct URLs can still advertise the same vacancy in several locations. Review shared requisitions before interpreting counts as independent openings.
5. Compare the new digest with prior queues and verify that existing IDs, feedback, applications and historical events survived. Discovery tags overlap. An employer's primary area alone cannot establish the technical content of a job.

## Publication dates and Apply ASAP

Run `python -m job_scout daily --current` to order the full active, untracked shortlist offline. It uses the stored assessments and the current clock. It does not refresh closed listings, rescore jobs, or consume alerts. Use `daily --rescore` after changing your profile or suitability preferences. Use `daily --last` for an exact historical digest, whose ages reflect the time it was generated.

A normal daily digest reports changes. A first scan can discover old listings. The `[new]` marker describes discovery, while the publication line gives the employer evidence. Apply ASAP displays qualifying Priority jobs first, once each, followed by the remaining Priority and Review jobs. The underlying classifications and fit-v3 scores stay fixed. All applications remain manual.

- Greenhouse `first_published` provides high-confidence original publication for that posting ID. The separate `updated_at` field records employer edits.
- Ashby `publishedAt` records the last publication. An advance on the same posting is recorded as a republication event. The original date stays unknown.
- Lever's public creation time does not establish publication. A missing, invalid, future, conflicting or timezone-free original timestamp earns no freshness bonus.
- First seen and last seen are local observations. An observed reopening after two complete absences preserves the original date. Job Scout cannot establish the first appearance of a vacancy that was reissued under an unrelated ID.

The first database open adds a publication table from cached employer fields. The existing snapshots, history and tracking remain intact. Inspect dates and events with `python -m job_scout history ID`.

| Age in elapsed UTC time | Freshness | Default ordering points |
|---|---|---:|
| Through 24 hours | Urgent | 5 |
| Over 24 through 72 hours | Very high | 4 |
| Over 72 hours through 7 days | High | 3 |
| Over 7 through 14 days | Moderate | 2 |
| Over 14 through 30 days | Lower | 1 |
| Over 30 days | Low | 0 |
| Unknown original date | Uncertain | 0 |

Only high-confidence Priority postings within 72 hours qualify for Apply ASAP. Within each section, ordering uses application priority plus the bonus, then the unadjusted priority and technical tie breakers. A recent Review or Audit job cannot jump into Priority. Days are elapsed 24-hour intervals.

Optionally copy [the example](../examples/freshness.example.toml) to `private/freshness.toml` or pass `--freshness PATH` to the daily command. The maximum bonus scales all bands proportionally from 0 to 10 points. The ASAP window accepts 0 to 72 whole hours. Set both values to zero for the original suitability ordering.

## SmartRecruiters in production

Add a `[[companies]]` entry with `provider = "smartrecruiters"`, the verified
company identifier as `board_id`, and the employer name. Keep the identifier
and case stable. Use `python -m job_scout daily` without `--sync-leads` for
local discovery. No pilot collection, OAuth grant or Sheets write is needed.
Use `daily --monitor` for the current distribution and `registry` for health.

The adapter uses the [public company Posting API](https://developers.smartrecruiters.com/docs/endpoints)
listed under [no authentication](https://developers.smartrecruiters.com/docs/authentication).
It follows the V-H1 US scope and interleaves title candidates from all eight
areas. The packaged phrases mirror the public example. The example TOML
controls the separate pilot only. Matching here determines which details to
download. Normal discovery, employment checks, fit-v3 and priority run on each
accepted detail. Jobs with unconventional titles can be missed. Previously
selected active or once-missing IDs are rechecked even after title changes.

* One provider lane spaces starts by at least 0.65 seconds. The local limits
  are 30 pages of 100 index entries and 100 selected details per employer.
  Larger detail pools rotate daily in UTC and are marked partial. Requests
  use the daily retry and cooldown policy. The limits are local safeguards.
* Inconsistent pagination fails the board. Invalid or inaccessible details
  mark it partial. Neither result advances missing counters. Explicitly
  closed postings are skipped. Stored source counts cover the selected
  details, so a complete run can return fewer jobs than an employer index.
* Only public, active US postings with matching company ID, posting ID,
  description and employer posting URL are accepted. Conflicting structured
  office restrictions are held out. A release date alone never creates a
  publication date or Apply ASAP flag.
* Source rows retain individual IDs and events. Verified duplicates share
  recommendation suppression. Equal titles alone do not establish identity.
  Monitor concentration after adding boards and compare the new cohort
  separately from openings and closures at existing employers.

### Other platforms

[Workday Recruiting](https://developer.workday.com/rest-api-explorer/docs/recruiting/v4)
has a documented API, but this project has no verified tenant authorization or
approved employer feed. The [iCIMS Job Portal API](https://developer-community.icims.com/applications/applicant-tracking/job-portal)
uses customer and portal identifiers and authenticated requests. Both remain
disabled pending specific permission and access. Do not infer a data license
from a public careers page or use undocumented browser endpoints.
