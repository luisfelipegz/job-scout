# Job Scout Web

Job Scout is a local Streamlit application for finding openings, reviewing matches,
tracking applications and comparing employer requirements with your skills.
You submit applications yourself. SQLite holds the working records. The Web app
uses the existing Legacy discovery and scoring code without requiring Google Sheets.

## Getting started

Use Python 3.12+ on macOS or a compatible Unix system. From the repository root,
create the environments once. Skip this step if they already exist.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -e '.[dev]'
python3 -m venv .venv-web
.venv-web/bin/python -m pip install streamlit==1.68.0
```

- `.venv-web` serves the interface. The discovery worker uses `.venv`.
- Neural inference, Recommended Skills and retraining use the Python executable
  configured in `web_shadow.py`, currently `/opt/anaconda3/bin/python3`. It needs
  NumPy, SciPy, scikit-learn, threadpoolctl and httpx. Use the versions recorded
  with the approved artifacts when reproducing results.
- **A fresh clone has no personal records or model.** Restore your matching
  private backup before using data-backed pages. The [examples](examples/)
  illustrate configuration only. They do not initialize the Web databases.

## Launching the application

Run this from the project root in Terminal and leave Terminal open.

```sh
.venv-web/bin/python -m streamlit run app.py --server.port=8501
```

Open [Job Scout](http://127.0.0.1:8501/). Use Control+C in that Terminal to
stop it. The local address and theme are set in `.streamlit/config.toml`.

## Applications

Use **+ Add Application** after submitting. Enter the company, position and
submission date. Include the job URL and CV when available to help match records.
Check possible duplicates before confirming a repeat application.

Search or filter by stage, CV and location. Expand a card to see the details and
**Application Progress**. **Edit** corrects metadata. **Edit Stage** records a
transition. Timestamped events use Chicago dates. Historical snapshots can have
unknown transition dates. **Delete** hides the record after confirmation and
keeps it in SQLite. There is no restore button.

## Job Discovery

Search both active columns by job title, company or location only.
Every search term must match, even if the terms appear in different fields.
Clear the search to restore the full ranked lists.

Review **Priority** first, then **Review**. Expand a lead to check concerns,
follow its link or edit the details and queue. **My Feedback** records a fit
rating and an optional explanation. Keep employer outcomes in Applications.
**Archive** removes a lead from the active queues and retains its history and feedback.

Select **Apply** to open a prefilled application form. Submit separately on the
employer’s website. Job Scout only records the application locally. Check the
details, add a fit rating if missing, confirm you submitted, then select **Save**.
Saving links the application to the lead and archives the lead as **Applied**.

Job Discovery and Statistics check submitted Applications each time they load.
A matching posting link or an exact normalized company and position hides a
recommendation, even after rejection or when a different board, location or
requisition is involved. Drafts and deleted applications are excluded. Missing
employers never match by title alone. For matching only, Job Scout ignores a
final (USA), (US), (United States), (U.S.) or (U.S.A.). It keeps seniority,
degree, year and specializations such as (US Equities). Displayed titles stay
as originally recorded.

Explicit manual archives suppress equivalent company/title recommendations
across sources. Older records with unclear archive reasons do not establish
a manual decision. Only an unambiguous vacancy in a complete employer feed
can reopen a confirmed closure. Temporary outages and expired listings also
need a later successful availability check for the same URL. Feed presence
alone is insufficient. Returning jobs pass normal screening and reuse their
original lead ID with prior archive evidence retained. Reopenings and
enrichments are counted separately from additions. Preliminary skips and
missing inputs are separate from inference failures.

Run `PYTHONPATH=src .venv/bin/python -B archive_reconciliation.py` from
the project root for a private preview. It compares active Website copies
with archived Legacy IDs, rechecks screening and simulates visibility changes
in memory only. Ambiguous or manually annotated cases stay unchanged.
The preview never writes a production decision.

For repeat roles, the queue shows one representative, preferring a verified full
description and combining source badges. Each original record keeps its own links,
feedback and notes. Conflicting preliminary identities are held outside the active
queue. Hidden records still count toward total leads and are not archived by this check.

### Discover More Jobs

This button starts a search of the 24 employer boards in [web_boards.toml](web_boards.toml).
Greenhouse, Lever, Ashby and SmartRecruiters cover trading, data science, AI,
scientific computing, physics and semiconductor engineering. The worker uses
only enabled, non-focused entries in `private/config.toml` whose exact provider
and board ID also identify an active, unrestricted public board in the registry.

To add a source, verify its public feed against the employer's careers site and
register it first. Copy its name, provider and exact board ID into a new
`[[companies]]` entry in the Web list. Set `enabled = false` there to pause it.
Workable and Recruitee currently have only focused Legacy entries.

Check the summary for unavailable boards and duplicates. Previously seen Legacy
postings can be skipped even if never shown here. SmartRecruiters samples selected
US posting details. Provider limits and the 180-second run timeout can reduce
coverage. Job-board account searches and mailbox imports are outside this workflow.

Legacy fit-v3 and the eligibility and priority rules select leads and assign
queues. The neural network helps order comparable leads **within** each queue.
It combines normalized fit and the neural score equally. Leads without a usable
prediction keep their positions. Discovery preserves manual queue choices and
does not train a model.

### Optional Gmail job alerts

1. In [Google Cloud](https://console.cloud.google.com/), use a dedicated project,
   enable the Gmail API and configure Google Auth Platform branding and audience.
   For personal testing choose External, Testing and add your own test account.
   Under Data Access select only `https://www.googleapis.com/auth/gmail.readonly`.
   Create a **Desktop app** client under Clients and download its JSON file.
2. Run `mkdir -p private/gmail && chmod 700 private/gmail`. Place the download at
   `private/gmail/client.json` and run `chmod 600 private/gmail/client.json`.
   Keep this folder local and outside shared backups. The Git-ignored refresh
   grant is an owner-only file (`grant.json`), unencrypted on disk. Access tokens
   stay in memory.
3. In Job Discovery select **Connect Gmail**. Complete Google's browser consent
   on this computer within two minutes. The callback uses a temporary loopback
   port. **Gmail Connected** means a local grant exists. **Disconnect** removes
   that grant and keeps leads and history. To revoke Google's grant too, use
   [Google Account connections](https://myaccount.google.com/connections).
   For expired or revoked grants, disconnect if necessary and reconnect.
   External testing refresh tokens can expire after seven days. Gmail read-only
   is a [restricted scope](https://developers.google.com/workspace/gmail/api/auth/scopes).
   Review Google's verification and security requirements before distributing.

Only **Discover More Jobs** reads Gmail. The grant technically permits reading
the entire mailbox. Job Scout limits list/get requests to a 14-day alert search
and checks sender, subject and Google-reported DMARC alignment before reading
bodies. It never changes messages, labels or read status. It skips attachments
and never requests email links, images or tracking pixels. The Gmail query uses the exact sender list in
[gmail_alerts.toml](gmail_alerts.toml), with no subject clause. It excludes
sent mail, drafts, spam, trash and messages with attachments. Local validation
requires an exact sender match and aligned Google-reported DMARC pass.
Application updates, rejections, recruiter and networking mail, newsletters,
promotions and account or security notices are screened before positive matches.

Shared English alert phrases still apply. Additional local templates cover
LinkedIn role-at-employer, hiring and short title-only subjects, Indeed job counts
and location digests, Glassdoor hiring and fit alerts, eFinancialCareers picked,
matched and recommended jobs, and Handshake top matches and role lists.
Handshake also recognizes quoted searches followed by occupational titles and
“and more”. For the configured Handshake senders at `g.joinhandshake.com`
and `notifications.joinhandshake.com`, a Google DMARC pass for
`joinhandshake.com` requires both DKIM and SPF passes matching the exact
sender subdomain. A mail service signature alone is insufficient.
Subject recognition is heuristic. A match does not guarantee extractable cards.
Earlier sender or subject rejections can be reconsidered within the search
window if the message has no stored posting evidence. After successful
extraction, historical rejection diagnostics remain available without
consuming another processing slot. Explicit parser revision retries still apply.
Broader candidate retrieval can spend more of the shared metadata allowance
on rejected messages. Check the provider diagnostics below for contention.

Each run checks up to 20 messages, including a one-time parser v4 retry for older
incomplete, invalid, excluded or conflicting alerts within the search window.
Direct ATS links can trigger up to
two extra verified employer boards. Job Scout never follows arbitrary tracking
links or signs into job sites. Links without usable role evidence remain private.
The leads database stores message IDs and parser versions in `gmail_messages`
and extracted card fields and outcomes in `gmail_postings`, without full emails.
Parser v4 rejects recommendation headings without treating the search phrase
as the job title. It combines consistent fields from the same posting's HTML,
accessibility labels and plain text. Conflicting identities stay private.
Fresh evidence can correct unedited preliminary cards in place after checking
submitted applications and eligibility. Disputed changes involving manual
decisions stay on hold. Earlier observations remain in private history. Extracted counts
one reference per posting URL per message. Duplicates include repeated identities
across messages and overlaps with known records or employer feeds. Feed matches
can also count as enriched. Missing or invalid titles without enrichment count
as unusable. Conflicts are reported separately.

Run these read-only commands from the repository root. Keep output private.

```sh
.venv/bin/python -B gmail_diagnostics.py --summary
.venv/bin/python -B gmail_diagnostics.py --latest-parser-only --summary
.venv/bin/python -B gmail_diagnostics.py --latest-parser-only
```

The registry is cumulative across runs. The latest-parser filter selects v4
observations only. Each reference represents one retained message/posting
observation after collapsing repeated links. Title quality, missing metadata
and conflicting references count observations. Outcomes and conflict totals
by posting count distinct identities. Superseded observations are counted
separately. Known postings can also match applications. Old parser conflicts
include reconstructable disagreements even when a prior outcome was retained.
The detailed listing omits message identifiers, tracking links and email bodies.

For provider coverage, run these offline commands after a connected discovery run.

```sh
PYTHONPATH=src .venv/bin/python -B gmail_diagnostics.py --providers
PYTHONPATH=src .venv/bin/python -B gmail_diagnostics.py --providers --latest-run
PYTHONPATH=src .venv/bin/python -B gmail_diagnostics.py --providers --detailed
PYTHONPATH=src .venv/bin/python -B gmail_diagnostics.py --providers --latest-run --detailed
```

**Coverage** sums observed events across recorded Gmail runs by default.
Repeated observations count again. The latest run is the latest Gmail attempt,
including failed workers. Disconnected website-only searches produce no Gmail
run. No earlier counts are reconstructed. A dash means unavailable. Zero means
none observed within the shared query and limits. The unknown row includes
IDs without attributable metadata. Sender attribution does not establish authenticity.

Candidates include unique IDs on returned pages and the recovery list.
The 20 shared slots include rejected and failed metadata reads. Deferred counts
cover only known pending IDs. An unread page token cannot identify its providers.
Compare LinkedIn slots on capped runs with attributed and unknown deferrals.
Scan time covers Gmail intake including authentication. Requests count Gmail
message API attempts including retries, excluding OAuth and employer requests.

Detailed counts separate sender, subject, authentication, age and size rejection,
unsupported MIME, no recognized links, invalid cards and successful parsing
(at least one usable title). A changed template may look like a zero-link email.
Preliminary and full recommendations are separate from evaluation attempts
and actual visible additions. Shared posting outcomes use the first fresh
reference, with later references counted as duplicates. Recovered references
are separate from newly extracted references.

The private leads database adds `gmail_coverage_runs` for counters and
`gmail_coverage_seen` for salted one-way message fingerprints, last provider
and outcome. Neither table stores message content, raw IDs, addresses or URLs.
Unsupported and zero-link observations can be checked again within the search
window after a parser version change.

#### Handshake extraction and controlled replay

Handshake revision 1 keeps shared parser v4. Top-candidate and saved-search
digests use the employer, title and conditions in a single linked table row.
Logo and text links must agree. Remote-only and additional-location indicators
stay in the location text. Compensation and employment type retain their
source notation. Plain text without a posting URL cannot establish a new job.

Only the two observed Handshake email hosts are decoded locally. The decoder
limits links to 4,096 characters and decompressed data to 16 KiB, requires
one supported numeric posting destination on `app.joinhandshake.com`, and
discards tracking parameters. It makes no outbound requests.

For historical sender-alignment and subject rejections, reauthenticate before
retrieving content. Pass the parsed results and independently verified URL
sets to `gmail_discovery.handshake_recovery` for at most two explicitly approved
messages. It checks the original rejection fingerprints and returns a fresh
batch for normal application, archive, duplicate and preliminary checks.
Store the screened batch and leads together in a transaction. Prior coverage
diagnostics remain intact. Already processed messages are skipped, and failed
validation schedules no automatic replay.

#### LinkedIn extraction and controlled recovery

LinkedIn revision 1 runs alongside shared parser v4. It reads each informative
posting anchor separately, keeps the title, employer, location, workplace mode
and explicit compensation, and checks other representations of the same URL.
An outer posting link keeps ownership of its table through nested same-ID
title links, including rows after the inner link closes. Nested conflicting
IDs are held for review. Social indicators and application buttons are
excluded from identity evidence.
A linked recommendation heading is contextual. A separate card for the same
posting can still establish a recommendation.

Historical replay is separate from normal discovery. `gmail_discovery.linkedin_targets`
selects previously registered LinkedIn posting URLs by observation revision,
including unversioned evidence in messages already marked v4.
`linkedin_recovery` accepts previously authenticated replay results and
prepares a batch without contacting Gmail or writing to SQLite. Review the
batch before calling `Batch.store` in a transaction. Newly resolved evidence
is held for separate screening. Replay does not update leads or applications.

Replay replaces a message as a unit. Missing IDs, incomplete cards or
conflicts block that message and submitted digests connected through shared
posting IDs. Independent messages can still succeed in the same transaction.
Two failed stored attempts pause revision 1 retries for an affected message. Superseded
observations remain in private history. Successfully updated observations
are excluded from subsequent revision 1 recovery. Search limits and sender
authentication are unchanged.

#### Glassdoor recovery

Glassdoor revision 1 reads the employer, position, location and explicit
pay or employment type inside each direct listing anchor. A 13-digit
`jobListingId` on the official partner listing page and an equivalent
`jl` link share a posting identity. Tracking parameters are discarded.
Redirect-only links are skipped. URL recognition does not verify availability.

On user-initiated discovery, the worker matches private coverage fingerprints
to previously processed Glassdoor messages marked `no_urls`. It retries them
within the existing shared allowance and repeats authentication, age and size
checks. A separate `gmail_messages.glassdoor_version` marker prevents repeated
attempts even when a message contains only unsupported links. Failed requests
remain retryable. Normal application and archive protections still apply.

```sh
.venv/bin/python -B gmail_diagnostics.py --provider glassdoor --summary
.venv/bin/python -B gmail_diagnostics.py --provider glassdoor --detailed
```

Recovered references count observations from previously empty messages.
Unique recovered postings count each identity once. Both can exceed visible
additions after screening and deduplication.

#### Indeed recovery

Indeed revision 2 follows nested layout tables inside the linked heading’s
card for employer and location. Only explicit pay and employment type can
come from sibling rows in its immediate wrapper. It keeps the recognized `jk` URL, captures
explicit pay and employment type when available, and leaves ambiguous fields
blank. Repeated references are grouped by posting. Conflicts are held.

The next user-initiated **Discover More Jobs** run prioritizes messages
with incomplete Indeed metadata, including revision 1 attempts, within the
existing 20-message budget.
Authentication, age and size limits still apply. The private
`gmail_messages.indeed_version` marker is independent of other providers.
Exact-URL preliminary leads are rechecked in place against applications,
manual archives, geographic screening and available employer postings.
Queue deduplication still applies. A recovered reference need not add a lead.

These read-only diagnostics show current evidence, including references
that gained employer or location data over their previous extraction.
Completeness measures field presence. Check conflict counts separately.

```sh
.venv/bin/python -B gmail_diagnostics.py --provider indeed --summary
.venv/bin/python -B gmail_diagnostics.py --provider indeed --detailed
```

#### eFinancialCareers recovery

Provider parser revision 2 uses direct plain-text `Apply now` links to close
individual cards across blank lines. It supports single recommendations and
both digest layouts. Visible text supplies the fields. Numeric posting IDs
group repeated observations, and matching direct HTML evidence can supplement
a card. Tracking links are never followed. Unknown fields stay empty and
contradictions are held for inspection.

Separate employer and location rows take precedence over punctuation inside
a title. Listing URL tokens can corroborate visible wording but never supply
missing fields. Conflicting locations remain disputed. Compensation and
employment conditions are parsed separately from the job identity. A standalone
workplace mode such as Remote can qualify the location without replacing it.

On user-initiated discovery, revision 2 retries older references with a
recognized listing ID and missing or displaced primary fields. Missing pay
or employment type alone does not trigger recovery. The worker reads the
containing digest within the shared 20-message limit and restricts provider
recovery to affected listing IDs. Complete sibling observations stay intact.
Normal metadata, authentication, age and size checks still apply.
A provider-specific `gmail_messages.ef_version`
marker is added on demand. Missing, conflicted or still displaced targeted
observations keep their previous evidence and version. After two unsuccessful
parses of a message, the private `gmail_messages.ef_v2_failures` counter
pauses automatic revision 2 recovery for review. A later parser revision
can still target the unresolved observations. The shared parser remains v4. Superseded evidence
stays in private history. No recovery is run by these offline commands.

```sh
.venv/bin/python -B gmail_diagnostics.py --provider efinancialcareers --summary
.venv/bin/python -B gmail_diagnostics.py --provider efinancialcareers --detailed
```

The summary counts current registry references and distinct posting keys.
Duplicate references exclude the first occurrence. Application matches are
reported separately. Recorded evaluation and addition totals are cumulative
events across observed coverage runs and unavailable before instrumentation.
Use `--providers --latest-run --detailed` to isolate one discovery run.
Keep the detailed output private.

**Website** and **Email** show independent discovery channels. A matching link
can add a badge to an existing record, including an archived one. Looking up an
email link alone does not earn a Website badge. Discovery backfills reliable
sources on the next run. Unverified origins stay blank.

**Limited Information** marks preliminary alerts and scored alerts whose
employer vacancy identity still needs confirmation. Check the employer's
site before applying. Neither kind of alert can train the model.

On **Discover More Jobs**, existing preliminary cards can be scored in place
from complete employer feeds already retrieved during the run. A verified
posting URL, board-scoped ATS ID or verified requisition confirms identity.
Without that link, a single active vacancy with the exact normalized employer
and title, compatible known location and no conflicting evidence may receive
a high-confidence evaluation. It retains Limited Information until independently
confirmed. Both paths require a usable description. Historical observations
alone never establish availability.

The employer URL, posting identity, evidence, verification time and description
hash are saved separately from the original link. Manual queue choices and
feedback survive updates. An employer lookup alone does not add Website.
An unsuccessful lookup retains the existing record. A successful assessment
that fails eligibility or selection leaves the record outside the active queue.
Only confirmed associations can proceed through the usual training checks.

### Offline preliminary screening audit

From the repository root, run `PYTHONPATH="$PWD/src" python screening_audit.py`
with the private registry, profiles and frozen technical-1 controls available.
Use a consistent snapshot without pending WAL writes. The command replaces
three ignored files under `private/phase4a/`. Preserve the original snapshot
before rerunning. A replays production, B and C expand title vocabulary,
and D holds selected cases for more evidence. `screening_calibration.py`
reproduces the historical D/E comparison and selection with matching private
inputs. It overwrites derived files. Use only on a disposable snapshot.
These are offline projections. Historical technical grades do not establish
preliminary relevance. Employer/title matches alone cannot verify a description.

### Evidence Required decision logic (Phase 4B.1)

Phase 4A is complete. The approved Strategy E uses technical title evidence
to identify selected category gaps, relevant internships and international
roles worth investigating. Investigation interest establishes neither employer
eligibility nor specialist qualifications. Geographic ranking stays unchanged.
Generic financial analyst/trader titles can still fall outside these rules.

The isolated `evidence_decision.decide(card, settings, protections=...)` function
returns a versioned decision. Callers supply application, archive, duplicate
and independently confirmed student eligibility protections. Only `continue`
can return the existing preliminary group. `evidence_required` and `excluded`
return no group. Unrecognized restrictions block investigation. The function
uses the original preliminary signals and has no dependency on audit data.

### Automatic reconsideration

Each **Discover More Jobs** run automatically matches promising previously excluded alerts against employer feeds already
retrieved. There are no extra searches, background tasks or manual review steps.
The original alert registry remains the source of evidence. An unambiguous
match must pass normal employer screening before it can appear in the queue.

A complete current board can also supply a previously unselected Legacy
posting with no application or feedback. An existing lead withheld by automatic
employer assessment can return in place. Applications, manual archives and
existing duplicate protections take precedence. Historical descriptions alone
cannot establish that a position is open. Unmatched alerts can wait for a
later feed or corrected metadata.

A small private `reconsider_cache` table in the leads database records decision
fingerprints and outcomes in the same transaction as discovery. Unsuccessful
assessments are retried when posting evidence, profile, settings, effective
Skills or active model change. Bump `web_reconsider.RULES` for assessment
changes outside the settings signature. fit-v3 still selects opportunities.
Skills and feedback-informed model updates affect neural ordering, and cannot
override eligibility, internship or geographic restrictions.

### Offline employer matching

Inspect active Limited Information leads from the repository root. Keep the
output private.

```sh
PYTHONPATH=src .venv/bin/python -B employer_diagnostics.py --summary
PYTHONPATH=src .venv/bin/python -B employer_diagnostics.py --detailed
PYTHONPATH=src .venv/bin/python -B employer_diagnostics.py --preview --detailed
```

This local diagnostic compares Web records with registered Legacy postings,
historical observations and optional graduate-directory references. Detailed
output includes candidate IDs, corroboration, conflicts, missing evidence and
last observation dates. A last observation does not establish current availability.

Confirmation requires a registered employer and independent posting evidence
(an official posting URL, board-scoped ATS ID or verified requisition).
A unique title and compatible location can support a strong candidate.
Multiple possible vacancies stay ambiguous. Archive and application flags
are independent of identity confidence. The optional preview simulates fit-v3
on suitable cached candidates as if they were active and unique. It labels
boards outside the normal search. These projections cannot verify availability.
All commands are local and read-only. None fetches postings, attaches
descriptions or changes the queue.

## Skills

Search for a skill and select its card to edit practical (P) and theoretical (T)
proficiency independently. **None** is an assessed absence. **Unknown** means
the level is unresolved. Web edits, additions and removals are private overrides
on the Legacy inventory. Removing a skill hides it and preserves its evidence.

## Statistics

This read-only page summarizes visible applications by stage and employer,
active and archived leads, and stored locations. **Recommended Skills** shows
up to 12 skills with job counts, required counts, practical levels and actions.

The analysis counts each posting once, giving applied jobs precedence over
Priority and Review leads. It reports missing or unverifiable descriptions.
It compares extracted requirements with current proficiency and verified project
evidence. **Acquire** flags an established absence, **Improve** a shortfall and
**Review** uncertainty. A rejection alone contributes no evidence of a skill gap.
See [how recommendations are ranked](docs/SKILLS.md#web-recommended-skills).

## Retraining

In Job Discovery, **Retrain Neural Network** builds a private candidate from
approved historical grades, eligible explicit Web ratings and current Skills.
Review the excluded examples, conflicts and grouped validation results. Small
samples and few new ratings limit what a score change establishes.

Only **Activate New Model** promotes a validated candidate. **Roll Back Model**
restores the previous version. The selected version applies on the next discovery
run. See [training inputs and validation](docs/TRAINING_DATASET.md).

## Private data and backups

Back up the complete `private/` directory securely while the app and workers are
idle. Use consistent SQLite backups and restore related files together. Verify
recovery in a separate directory before replacing working data.

| Private path | Contents |
|---|---|
| `web/applications.sqlite3`, `web/leads.sqlite3` | Application history, leads, descriptions, feedback and ordering |
| `job-scout.sqlite3`, `web/skill-overrides.sqlite3` | Legacy postings, source registry, historical links, skills and Web edits |
| `config.toml`, `profile.toml`, `search.toml`, `priority.toml`, optional `h1/access.toml` | Employers, candidate context, preferences and policies |
| `qualification/`, `training/` | Evidence, labels, manifests, frozen inputs, models and activation state |

Keep private data, credentials, exports and backups out of Git. The top-level
Sheets CLI and daily sync hook are retired. Historical modules and local links
remain. Preserve any [legacy recovery journals](docs/SHEETS.md).

## Development

Prioritize practical improvements in ordinary use, keep implementation small,
preserve opportunities for reassessment with stronger evidence, and retain
offline tests, privacy safeguards and independently reviewed checkpoints.

### Permanent calibration policy

Manual calibration is closed. Do not request new samples, ratings exercises,
competency questionnaires or repeated preference confirmations. Never require
such work for development, evaluation or deployment. Use existing evidence,
automated checks and feedback arising naturally from ordinary use.
Keep investigation interest, technical qualifications, eligibility, availability,
personal preferences and application decisions separate. Silence carries no
negative signal. Applications, archives, skips and exclusions do not establish
qualification labels. Keep private judgments outside Git and training inputs.
Document uncertainty and choose conservative defaults.

Run these offline checks from the repository root. The ML environment also
needs pytest for the second test command.

```sh
export PYTHONPATH="$PWD/src" MYPYPATH=src
.venv/bin/python -m pytest -q tests/test_application*.py tests/test_lead_bank.py tests/test_web_discovery.py tests/test_skill_bank.py tests/test_web_statistics.py
/opt/anaconda3/bin/python3 -m pytest -q tests/test_web_recommendations.py tests/test_training_qualifications.py tests/test_web_shadow.py
.venv/bin/ruff check .
.venv/bin/ruff format --check .
.venv/bin/mypy --python-executable .venv-web/bin/python --follow-imports=silent app.py
.venv/bin/mypy --python-executable /opt/anaconda3/bin/python3 --follow-imports=silent web_recommendations.py
.venv/bin/python check_training_types.py --python-executable /opt/anaconda3/bin/python3
```

Some frozen manifests verify exact script bytes. Use the [documented type
checker](docs/TRAINING_DATASET.md#type-checking-frozen-experiments) and avoid
reformatting fingerprinted experiments.

## Technical references

- [Legacy discovery and recovery](docs/DAILY.md) · [Employer sources](docs/EMPLOYER_DISCOVERY.md)
- [Qualification extraction and skills](docs/SKILLS.md) · [Historical evaluation](docs/EVALUATION.md)
- [Feedback and historical links](docs/PASSIVE.md) · [Legacy Sheets records](docs/SHEETS.md)
- [Design requirements](docs/REQUIREMENTS.md) · [Development history](docs/ROADMAP.md)
