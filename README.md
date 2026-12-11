# Job Scout

Job Scout is a planned Python tool for turning public job postings into a ranked shortlist. The goal is to help job seekers decide which opportunities to review first and understand why each role matches their preferences.

**Status** — Planning. This repository contains project documentation and Git ignore rules. There is no runnable application yet.

## Roadmap

- [ ] Retrieve public postings from sources that permit automated access.
- [ ] Normalize job titles, employers, locations, and source links, then remove duplicate listings.
- [ ] Rank roles against user preferences and show the factors behind each score.
- [ ] Add an optional Google Sheets export for reviewing shortlisted roles.

## Privacy and configuration

Keep private data separate from source code.

| Content | Local storage |
| --- | --- |
| API keys and environment variables | `.env` |
| Google OAuth credentials and Sheets tokens | `credentials/` |
| Application history, résumés, and personal exports | `private/` |

These paths are ignored by Git. Use GitHub Actions secrets for any future workflows that need credentials. Keep personal records out of workflow logs, issues, and pull requests.

Before committing, check `git status --short` and review the staged content with `git diff --cached`. Ignore rules do not protect files already tracked by Git.
