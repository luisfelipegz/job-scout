# Google Sheets tracker pilot

Applications are always submitted manually. Connecting a Google account, viewing a posting or saving a lead cannot submit an application. The optional integration targets a single existing tracker with the layout described below. Use a private workbook and check its sharing settings before syncing.

## One-time desktop setup

1. In [Google Cloud](https://developers.google.com/workspace/sheets/api/quickstart/python), select a project, enable the Google Sheets API and configure the Google Auth Platform consent screen. Add the account that edits the tracker as a test user if the app is in external testing.
2. Under [Google Auth Platform → Clients](https://console.cloud.google.com/auth/clients), create a **Desktop app** client. Download the JSON. Keep it on your computer. Never paste a client secret, authorization code or token in chat.
3. From the repository root, activate the project's virtual environment. On macOS or Linux, replace the download path below with the actual filename.

```sh
source .venv/bin/activate
mkdir -p private/sheets
chmod 700 private/sheets
install -m 600 "$HOME/Downloads/your-downloaded-file.json" private/sheets/client.json
```

4. If configuration is absent, create `private/sheets/config.toml` with the following entry using the ID between `/d/` and `/edit` in your tracker URL. Preserve an existing configuration.

```toml
spreadsheet_id = "REPLACE_WITH_TRACKER_ID"
```

5. Run the following commands. The first opens Google's consent page in your default browser. Check the client and account. A successful callback on the local loopback interface stores the access and refresh tokens in the owner-only private directory.

```sh
python -m job_scout sheets auth
python -m job_scout sheets status
python -m job_scout sheets sync --dry-run
```

The [desktop OAuth flow](https://developers.google.com/identity/protocols/oauth2/native-app) uses PKCE, random state and the [Sheets scope](https://developers.google.com/workspace/sheets/api/scopes) `https://www.googleapis.com/auth/spreadsheets`. That scope can access spreadsheets available to your account. This client restricts requests to the configured ID. A narrower per-file Drive grant requires a separate user file-selection flow for a pre-existing workbook. No Drive-wide scope is requested. The desktop app has its own authorization, independent of the connected Google account in chat. Run `sheets auth` again if consent expires or is revoked. Status reports local token presence, initialization, links and unresolved writes. It does not validate a token over the network.

## Review and approval

A dry run reads the workbook, validates its identity, counts dated applications against Dashboard B4, and writes a private preview to `private/sheets/plan.json`. Review every proposed range and warning. The optional `--dry-run --snapshot` reads an existing local `inspect.json` in Sheets API grid format. It cannot authorize a write.

For the first write, make a recoverable backup and review a fresh live dry run. After approval only, repeat the command with `--approve CODE` in place of `--dry-run`, using the displayed 15-minute code. A changed plan requires another review. Avoid simultaneous edits during sync. The API cannot prevent a change in the interval between the final read and the batch. Each write saves a private pre-write JSON grid snapshot, rereads the plan before sending a single batch, then checks IDs, values and dashboard totals. Keep Google version history or a native copy for full-fidelity restoration.

After initialization:

```sh
python -m job_scout sheets sync
python -m job_scout daily --sync-leads
```

The optional daily flag runs standard reconciliation only after a successful live daily scan and after local history commits. A sync error leaves discovery intact. It cannot add a submitted application. Standard sync can import manual statuses and activity for linked jobs. Use the same daily configuration as the tracker. The lead export uses active public sources in the local registry and the default local freshness policy.

## Workbook ownership

- **Job Scout Leads** uses stable local IDs in A. New rows follow current recommendation order with Apply ASAP highlighted. Existing rows keep their positions. Filter or sort the full table, never a single column. A–N and P belong to Job Scout. Original publication and elapsed whole days stay blank when uncertain. P records the last change synchronized for that row. Edit O to New, Interested, Revisit, Dismissed or Applied. Enter optional plain text in Q (Feedback / Rejection Reason). Do not reuse a database with unrelated IDs.
- **Applications** has its original 15 headers in row 4. Only a confirmed application can populate an empty, preformatted row from row 5 onward. Job Scout writes the actual submission date, employer, title, career track, location, URL, CV ID and Applied stage. F, G, I, K, M, N and O stay untouched. Fill in work type, source, priority, cover letter, compensation and notes yourself as appropriate. The existing formula in N must already be present.
- **CV Versions** must contain the confirmed ID in column A, and that ID must also be allowed by the destination J dropdown. Choose the career track exactly as offered in D. The stage dropdown in L must include Applied. The Lists tab and Dashboard formulas are never edited.
- **Activity Log** stays manually authored. Record interviews, replies, assessments and follow-ups there. For uniquely matched linked applications, sync mirrors event type, summary and next action into local history. Ambiguous entries stay in Sheets. An edited event can produce a new historical note.

### Everyday feedback

Run `python -m job_scout daily --sync-leads` to import edits after discovery.
The printed digest precedes this import. Use `python -m job_scout sheets sync`
to import edits without another search. Use `python -m job_scout history 123 --details`
with the lead ID to see private notes and decisions.

- Choose Dismissed and optionally explain why. Notes are saved verbatim. A short
  set of keyword rules tags practical restrictions before technical gaps.
  Ambiguous notes fall back to other. A comment alone records an observation.
  Leaving Q blank creates no negative signal. Clearing Q retains prior history.
- Applied records the local application and suppresses repeat recommendations.
  No submission date, CV or tracker entry is inferred. Use the explicit workflow
  below to add a confirmed record or link an existing one. Later stages are preserved.
- Sort the entire A–Q range. Invalid IDs and conflicting edits stop sync.
  Existing 16-column sheets remain supported. After a backup, append Q with
  the exact header `Feedback / Rejection Reason` and extend the existing filter
  through Q before entering notes. Routine sync never migrates an existing sheet.
  Notes remain private to your workbook and local files, including sync backups.

## Confirming submissions and linking

These are fictional dry-run examples. Substitute a real ID and actual submitted details. The date is evaluated in the spreadsheet time zone.

```sh
python -m job_scout sheets sync --dry-run --applied 42 --date 2026-01-16 --cv CV-EXAMPLE --track "Research Scientist"
python -m job_scout sheets sync --dry-run --link 42 --row 17
```

Choose one workflow. Repeat it with the same arguments and `--approve CODE` only after verification. Linking associates a matching existing row without changing it. Canonical URL or normalized company and title matches block duplicate inserts. Review listings with different names or URLs manually. The local `track` command alone cannot export an application. Use Applications L for later stage changes. Sync imports them and records local history. If both sides disagree, restore the intended values explicitly before retrying.

## Recovery and privacy

A failed acknowledgement leaves `pending.json` in the private directory. Run a dry run to check the outcome. If the batch is confirmed, normal sync finalizes local state without submitting it again. A mismatch blocks automatic retry. Check the private plan, pre-write snapshot, actual rows and version history before any manual recovery. Keep the journal until the remote outcome is known. Restore the matching private SQLite backup if local linkage was lost.

The workbook snapshots, plan, credentials, reports and database are sensitive and unencrypted. Keep the folder owner-only, remove obsolete backups after verification, and revoke access in Google account settings before deleting tokens when disconnecting. Never share those files or commit them.

### Historical application reconciliation

```bash
python -m job_scout sheets reconcile
python -m job_scout sheets reconcile --save-local
```

Both commands only read the spreadsheet. The first previews matches. The
second refreshes a private local index of tracker rows, submission dates,
stages, identity hashes and verified posting links. Rerun it after manual
tracker changes to refresh this index. It does not create two-way bindings or
overwrite local feedback, application stages, CV choices or notes. The existing
explicit sync and link commands remain separate.

The matcher checks each URL in a cell, preserving job identifiers and ignoring
known tracking parameters. It requires a direct posting URL containing the
provider ID, a matching employer and normalized title, and one unambiguous
posting group. Repeated URLs and conflicting matches are held. A shared title
alone cannot confirm a submission. A verified group is suppressed from daily
recommendations and Second Look regardless of the original application stage.
Unmatched applications still contribute to tracker row counts. These counts
are never added to local submissions to estimate unique applications.
