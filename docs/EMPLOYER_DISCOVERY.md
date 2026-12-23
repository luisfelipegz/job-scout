# Employer discovery and daily operation

The original registry recorded configured sources, aliases, checkpointed scans and
job identities. It could only schedule boards already supplied in TOML. A complete
board read and an employer name in an external listing are different evidence.

## Initial intake and repeatable operation

Work from the repository root with the project environment activated. Keep the
configuration, input files, local reports and SQLite backups inside ignored
`private/`. Before bulk enrollment make a SQLite backup with SQLite's backup API
and save a copy of the configuration. Do not run two discovery processes on the
same provider. No scheduler, paid service or spreadsheet write is enabled here.

Use public listing directory JSON with `company_name,title,url`, or authorized CSV
alerts/exports with `company,title,url,application_url,careers_url,domain`. Empty
optional fields are allowed. Preserve the original listing in url and put the
actual employer posting link in application_url. Do not enter a guessed employer
for an anonymous recruiter listing. Search-engine and employer referrals use the
same CSV. Do not supply cookies, private redirect links or credentials.

The run used [Simplify new graduate](https://github.com/SimplifyJobs/New-Grad-Positions)
and [intern directory](https://github.com/SimplifyJobs/Summer2027-Internships)
links as employer seeds only. It also used [Remote In Tech](https://github.com/remoteintech/remote-jobs)
frontmatter. Refresh local copies only where permitted. The optional archive
`private/wide/remote.tar.gz` is read as data, never extracted or executed.
For a local alert import use the following commands, appending any public listing
JSON files to the first command. Rebuild from the full set of saved inputs to retain
the full candidate report.

```sh
python -m job_scout.expansion.directory private/wide/referrals.csv private/wide/New-Grad-Positions.json private/wide/Summer2027-Internships.json
python -m job_scout.expansion.intake 30 private/wide/combined.json
python -m job_scout.expansion.enroll private/wide/combined.json
python -m job_scout.expansion.enroll private/wide/combined.json --limit 30 --apply
python -m job_scout daily --due
python -m job_scout daily --monitor
python -m job_scout registry --coverage
```

The first two commands assemble candidate records and probe a bounded batch.
Repeat with a larger budget after a pilot. The third command updates a private
review report. Only --apply appends validated boards to private/config.toml and
ingests their fresh feeds through daily scoring. Do not edit the generated JSON
or cache by hand. Use trusted local inputs. The local SQLite registry plus config
control future monitoring. Use daily without --due for a full refresh. For hands-off
operation schedule the activated environment's Python at a daily interval in the
project directory with a single writer. Do not add --sync-leads. Run intake
periodically after adding new alerts. There is no mailbox polling.

## Validation and limits

- A candidate must resolve to an allowed HTTPS provider with a safe board ID.
  Fetches use fixed provider URLs. No links embedded in descriptions are fetched.
  Require a complete nonempty feed with consistent job identities and hosted URLs.
  Workable uses its account endpoint and public shortcodes. SmartRecruiters uses
  selected US details. Empty or incomplete probes stay out of new enrollment.
- Evidence includes source file, original URL, canonical board and observed count.
  Name normalization and domain collisions trigger holds. A directory name or
  domain is attribution evidence, not proof of corporate ownership. Unresolved
  companies, subsidiaries, alternate brands and custom application hosts need
  verification. Never merge distinct requisitions by title. A board can be
  monitored even when no jobs pass the occupational screen.
- Expanded boards use focused mode. Inspect the entire normalized feed except for
  the existing SmartRecruiters page/detail limits. Keep broad technical titles,
  existing discovery tags and previously active IDs even after a title edit.
  No location allowlist. Preserve the established postdoc, eligibility and
  geographic checks in production assessment. Original boards retain their scope.
  Scans count scoped postings. The private probe cache records feed totals.
- Six bounded provider lanes, one in flight per provider, preserve cooldowns and
  retry budgets. A fresh validation snapshot is reused only for initial ingestion.
  Subsequent focused requests use HTTP validators when supplied. No stale response
  substitutes for a failed request. Monitor transfer counts in private/wide/http.tsv.
  No validators means full transport. Only content/settings changes need rescoring.
  First enrollment uses up to six scoring processes and one SQLite writer.
- --due checks original sources every run, active expansion boards after 20 hours
  and quiet/failed ones after 68 hours. A complete scan must miss an ID twice to
  flag possible closure. A partial scan cannot mark a job missing.
  Re-run enrollment after interruption. Completed boards are skipped. Use normal
  daily if validation caches have expired. Restore the matching config and backup
  together only if there have been no later decisions. Otherwise disable affected
  boards and retain their history.
- Private output files include combined.json, unresolved.json and registry.json.
  The historical comparison recipe, where present, is
  `python private/wide/report.py`. It requires the pre-expansion database and
  matching private workbook extract. The offline projection is never approval.
  Re-read live data and inspect filter and validation ranges before any future sync.

## Source feasibility

| Source | Status | Access and limitations |
|---|---|---|
| Greenhouse, Lever, Ashby | Live and tested | Employer public feeds. Snapshot freshness depends on employer publishing and successful requests. Lever uses offset pagination. |
| [SmartRecruiters](https://developers.smartrecruiters.com/docs/posting-api) | Live and tested | US index and selected details. Larger employers can hit page or detail budgets. |
| [Workable](https://workable.readme.io/reference/jobs-1) | Live and tested | Public account widget. Merge identical shortcodes across locations only when other fields agree. |
| [Recruitee XML](https://support.recruitee.com/en/articles/8213076-faq-api) | Live and tested | Public raw XML. No authenticated JSON token used. |
| [Handshake / AI](https://support.joinhandshake.com/hc/en-us/articles/218693388-Saving-Job-Searches-and-Receiving-Job-Alerts) | Import-only | Saved search alerts where available. [Partner access](https://support.joinhandshake.com/hc/en-us/articles/360000869147-University-Technical-Support-Guidelines-and-Resources) is distinct from seeker access. The company's own hiring board covers only its own roles. |
| [Indeed](https://docs.indeed.com/job-sync-api/) | Import-only | Job Sync is employer/ATS publishing. Import authorized referral links only. |
| [LinkedIn](https://learn.microsoft.com/en-us/linkedin/talent/job-postings/api/overview) | Import-only | Authorized job posting partners. No general seeker-search permission established. |
| [eFinancialCareers](https://www.efinancialcareers.com/) | Import-only | No licensed general search feed verified. Use permitted alert links. |
| [Adzuna](https://developer.adzuna.com/docs/terms_of_service) | Implemented but awaiting credentials | Existing experimental search only. Confirm attribution, retention and license before use. |
| [Workday](https://developer.workday.com/rest-api-explorer/docs/recruiting/v4), [Teamtailor](https://docs.teamtailor.com/), [Breezy](https://developer.breezy.hr/reference/authorization), [Rippling](https://developer.rippling.com/documentation/rest-api/essentials/how-to-get-api-access) | Research completed, integration unavailable | No authorized general feed established here. Tenant/partner access, credentials and integration terms require separate review. |
| [Personio](https://support.personio.de/hc/en-us/articles/207576365-Integrate-jobs-from-Personio-into-your-website-via-XML) | Research completed, integration unavailable | Employer-enabled XML is promising. No verified target feed tested in this run. |

CSV import costs no API requests until a direct board is checked. Coverage and
freshness depend on the supplied alerts. Partner licensing costs are unknown.
Neither a referral nor an application URL alone establishes an active job.

## Reading the coverage report

`expansion.coverage.measure` runs over a read-only SQLite snapshot. Use the same
geographic policy for both snapshots. A US-tagged posting has a positive US
geography assessment and at least one discovery tag. The narrower occupational
count also requires a technical title and removes common internship, task work
and research-participant phrases. It is a diagnostic, not an eligibility decision.
New board feeds can be verified but yield zero scoped openings. Provider counts
include those boards. Counts by location and discipline can overlap.

The application recall diagnostic matches unique canonical URLs with an explicit
source job ID, ignoring a leading www and normalizing Ashby board casing. It
does not lower-case the requisition itself. Repeated URLs, company titles without
matching identifiers and related roles are for inspection only. An active match
today cannot establish whether Job Scout identified the posting before submission.
Keep seeded referrals separate when reporting discovery performance.
