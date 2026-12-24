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

Review **Priority** first, then **Review**. Expand a lead to check concerns,
follow its link or edit the details and queue. **My Feedback** records a fit
rating and an optional explanation. Keep employer outcomes in Applications.
**Archive** removes a lead from the active queues and retains its history and feedback.

Select **Apply** to open a prefilled application form. Submit separately on the
employer’s website. Job Scout only records the application locally. Check the
details, add a fit rating if missing, confirm you submitted, then select **Save**.
Saving links the application to the lead and archives the lead as **Applied**.

### Discover More Jobs

This button searches live employer feeds. The Web worker checks its six-board
allowlist against private configuration and the active public registry. Its scope
is narrower than the [Legacy daily command](docs/DAILY.md). Check the run summary
for unavailable boards and duplicates.

Legacy fit-v3 and the eligibility and priority rules select leads and assign
queues. The neural network helps order comparable leads **within** each queue.
It combines normalized fit and the neural score equally. Leads without a usable
prediction keep their positions. Discovery preserves manual queue choices and
does not train a model.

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
