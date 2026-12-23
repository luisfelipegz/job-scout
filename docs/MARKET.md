# Marketplace referrals

Run from the project root with the virtual environment activated. LinkedIn and
Handshake are referral channels. Employer boards remain the verification and scoring
source. Public search results, alert deliveries and employer feed hits have different
denominators. Never sum them as unique open jobs.

## Configure alerts

Create separate nationwide US searches for Quantitative Researcher,
Quantitative Trader (also Graduate Quantitative Trader), Quantitative Developer,
Applied Scientist, Research Scientist, Machine Learning Research Scientist,
Research Engineer, Data Scientist, Scientific Software Engineer, Computational
Scientist, Semiconductor Research Engineer and Physicist. Add US remote variants
where capacity permits. Keep national coverage, then narrow locally. Add a
separate industry postdoc search on Handshake. Use full-time, graduate or PhD
and early-career filters where available. Keep an unrestricted search alongside
any sponsorship or OPT filter. Silence about sponsorship establishes nothing.

- [LinkedIn job alerts](https://www.linkedin.com/help/linkedin/answer/a508396)
  support daily or weekly email. Choose daily.
- [Handshake search alerts](https://support.joinhandshake.com/hc/en-us/articles/218693388-Saving-Job-Searches-and-Receiving-Job-Alerts)
  depend on the signed-in network and school permissions. Check your institution,
  alumni access, profile and [work authorization settings](https://support.joinhandshake.com/hc/en-us/articles/115015978207-Student-Work-Authorization-Information).
  Choose employment alerts, separate from AI task invitations. Unknown access
  limits remain unknown. The client cannot inspect saved-search settings.

## Gmail on macOS

1. Create the Gmail label `JobScout` and expose it in IMAP. From a genuine job
   alert from each service, use **Filter messages like these**, restrict to job
   alerts or recommendations, apply this label and include matching conversations.
   Keep ordinary correspondence outside the label. Use original messages,
   not forwarded copies. The parser checks the first Authentication-Results
   header for the configured receiving server and aligned DMARC pass. Only use
   mailboxes whose receiving service removes forged results for its own identity.
2. For a personal account supporting [Google app passwords](https://support.google.com/mail/answer/185833),
   enable two-step verification and create a dedicated revocable app password.
   Store it in macOS Keychain Access as a password item named `JobScoutAlerts`
   with your Gmail address as the account. Never use your primary password.
   App passwords can grant broad mail access despite the client's read-only
   behavior. A dedicated mailbox reduces exposure. If your administrator blocks
   app passwords, use approved IMAP OAuth access or stop. No Sheets token reuse.
3. In a private shell, substitute your own address. Run this block on each daily
   invocation or in your existing local runner. Do not enable shell tracing.

```bash
source .venv/bin/activate
export SCOUT_IMAP_USER='your-address@example.org'
SCOUT_IMAP_PASSWORD="$(security find-generic-password -a "$SCOUT_IMAP_USER" -s JobScoutAlerts -w)" &&
  SCOUT_IMAP_PASSWORD="$SCOUT_IMAP_PASSWORD" python -m job_scout market
unset SCOUT_IMAP_PASSWORD
```

The defaults are `SCOUT_IMAP_HOST=imap.gmail.com`, `SCOUT_IMAP_FOLDER=JobScout`
and `SCOUT_AUTHSERV=mx.google.com`. Other authorized IMAP services require
these overrides and compatible sender authentication headers. An externally
refreshed `SCOUT_IMAP_TOKEN` uses XOAUTH2 in place of the password. No timer
is installed. Only run one instance at a time. Add `--tracker` for a fresh
read of Applications using the existing local Sheets authorization. Otherwise
the saved history can be stale. Always recheck applications before any write.

## Daily operation and boundaries

- IMAP over TLS opens the folder read-only, searches sender domains, fetches
  unseen UIDs via BODY.PEEK and deduplicates hashed message IDs. It retains
  extracted fields in private files, never raw messages. Arrival uses INTERNALDATE.
  Explicit posting text remains separate. Alert arrival never implies a fresh job.
  Unsupported redirects, cards without an identifiable link or employer,
  template changes and messages above 3 MB can reduce coverage. Partial messages
  can omit cards. No tracking links are followed. Review per-source health even
  when the command finishes. Missing credentials are not zero-delivery evidence.
- For authorized exports or user-initiated public-index searches use
  `python -m job_scout market --index private/market/index.json --no-mail`.
  Input is a JSON array with company, title, url and optional location, query,
  received, published and application_url strings. Use original marketplace URLs.
  Keep query timestamps and coverage in a private query log. This is a supplied
  snapshot, not an autonomous web crawler. Use `--snapshot --no-mail` to
  replay cached feeds without contacting mail or ATS servers.
- Inspect `private/market/report.json`, `review.json`, `unresolved.json`
  and `runs.jsonl`. The referral ledger reuses the discovery pilot schema.
  Negative IDs are local references only. Title matches remain tentative.
  Conflicting claims require inspection. The command checks configured aliases,
  trusted directory links and supported ATS paths, including explicit tracker links.
  A board inferred from an alert needs employer ownership review. No guessed URLs.
  Store verified employer links as company and url objects in private/market/boards.json
  and use the existing intake candidates format in private/market/directory.json.
- Only complete employer feeds supply new scored candidates. Known jobs stay
  in the daily workflow. For monitored boards the referral report focuses on
  same-title candidates. Other roles on newly found boards are labeled separately.
  Check historical application holds, credentials, specialist requirements,
  seniority and real availability. A review score does not establish a 2/3 or 3/3 grade.
- Use the existing [board intake and enrollment workflow](../README.md) for
  verified new boards before promoting postings to production. Run
  `python -m job_scout daily --due` for regular discovery. Reconcile against the
  current tracker and use the existing approval-gated shortlist workflow.
  Marketplace imports cannot append spreadsheet rows, overwrite statuses,
  or bypass the rolling cap. Never publish private files.

## Access and cost comparison

| Route | Access, scope and search | Limits, descriptions and freshness | Cost, reliability and reuse |
|---|---|---|---|
| [LinkedIn Talent APIs](https://learn.microsoft.com/en-us/linkedin/talent/job-postings/api/overview) | Approved partner agreement, employer posting operations | No general candidate search, paging or candidate feed assumed | Contract-specific pricing and data restrictions. Unsuitable for this search |
| [Handshake partner access](https://support.joinhandshake.com/hc/en-us/articles/360000869147-University-Technical-Support-Guidelines-and-Resources) | Institutional approval, scope depends on relationship | No verified student job-search API, limits and descriptions unknown | Contract-specific. Do not automate accounts or reuse institutional records |
| Native saved searches and email | Each service's visible jobs and location filters | Delivery subset, no paging, partial cards, alert cadence and mail lag | No new provider fee here. Template-dependent. Personal review only |
| User-initiated browser or permitted export | Visible listings, US or remote queries | Service-specific pages and full text where visible, point-in-time | Existing access only. No session automation, copying restricted data or resale |
| Public indexing | Indexed pages on both domains, keyword and location hints | Engine-dependent limits, incomplete snippets, potentially stale | No paid integration activated. Follow index and publisher terms, verify originals |
| [Adzuna](https://developer.adzuna.com/docs/terms_of_service) | Existing optional adapter, US keyword and location queries with app ID and key | Paged search, snippets and redirects, indexing lag unknown | Check plan quotas and licensing before activation. No guarantee of LinkedIn or Handshake coverage |
| Other licensed data vendors | Require documented rights to both source and intended use before trial | Require sample US results, paging ceilings, text rights, source IDs and update SLA | No verified agreement or quote. Avoid paying for unverified provenance |

Measure distinct open US requisitions absent from monitored boards after
application suppression. Compare incremental reviewed matches per week and
cost per additional credible match before paying for more coverage.
