# Legacy Google Sheets tracker reference

The top-level Sheets CLI has been retired. Daily discovery runs independently.
Job Scout Web uses local SQLite records. This document describes historical
snapshots and recovery information, not an active synchronization procedure.

## Historical workbook layout

- **Job Scout Leads** stored persistent IDs in A, manual status in O, last
  synchronization in P and optional feedback in Q. Older exports ended at P.
  An Applied lead alone did not establish a submission date or CV.
- **Applications** stored submitted applications starting at row 5. Imports
  used the row 4 headers, spreadsheet date serials, job hyperlinks and the
  Dashboard B4 count. Identity hashes covered date, employer, title, URL and CV.
- **CV Versions** and **Lists** supplied validation choices. **Activity Log**
  contained manually recorded events, some mirrored in local history.

## Recovery and privacy

The pilot used desktop OAuth and a single configured workbook. Keep the
configuration, credentials, snapshots, backups and journals under
`private/sheets/` private and out of Git. A local preview or exported
snapshot cannot authorize a write.

The pilot rechecked the approved plan before a batch write and verified
the workbook afterward. A pending journal can indicate a lost acknowledgement
even if a remote write succeeded. Preserve `pending.json` and any separate
`rolling-pending.json` until the outcome is known. Do not replay a batch
blindly. Compare the journal, pre-write snapshot, workbook version history
and corresponding SQLite backup before considering manual recovery.
The local `sheet_sync` state holds historical lead and application bindings.

### Historical application reconciliation

The Legacy `historical_apps` index stored row numbers, submission dates,
stages, identity hashes and verified posting links separately from two-way
sync bindings. Historical feedback, CV choices and notes remain local.

The matcher checks each URL in a cell, preserving job identifiers and ignoring
known tracking parameters. It requires a direct posting URL containing the
provider ID, a matching employer and normalized title, and one unambiguous
posting group. Repeated URLs and conflicting matches are held. A shared title
alone cannot confirm a submission. A verified group is suppressed from daily
recommendations and Second Look regardless of the original application stage.
Unmatched applications still contribute to tracker row counts. These counts
are never added to local submissions to estimate unique applications.
