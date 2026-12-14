# Phase VI — Skill intelligence and career optimization

The long-term question is which skills would improve realistic opportunities for a given learning budget. VI-A measures observed demand only. Popularity and marginal benefit are different quantities.

## Roadmap and gates

|Stage|Scope|Review gate|
|---|---|---|
|VI-A implemented|Offline extraction, normalized demand, eight overlapping categories, breadth, concentration and evidence|Repeatable read-only reports, tested classifications, real excerpt checks and known error modes documented|
|VI-B proposed after A|Separate demonstrated, partial, undocumented, uncertain and explicitly confirmed gaps using CVs, projects, profile and feedback|Trace every inference to evidence. Missing CV keywords cannot establish missing competence. Distinguish communication gaps from learning needs.|
|VI-C proposed after B|Change one supported skill at a time while holding unrelated barriers fixed|Show changed and unchanged opportunities. Technical-fit scores are not calibrated hiring probabilities.|
|VI-D proposed after C|Compare complementary skill combinations under time budgets|Use uncertain learning-time estimates conditional on prior experience and test sensitivity to ranges.|
|VI-E proposed after D|Compare recommendations with feedback and sufficient application outcomes before workflow integration|Account for selection bias in observational outcomes. Require separate review before retraining or changing production.|

Before VI-B, review recurring employer text and ambiguous framework alternatives across all areas, keep unsupported terms unknown and require an explicit evidence contract for CV and project sources. Aggregate demand can support exploration. Individual mandatory requirements still need source corroboration. Any subsequent phase requires separate approval.

## Usage

Run in the project virtual environment after a completed daily scan with the usual private settings. No network access or new dependencies are required.

```bash
python -m job_scout skills demand --top 30
python -m job_scout skills demand --category ml
python -m job_scout skills demand --category quantitative
python -m job_scout skills explain pytorch --category ml --top 10
mkdir -p private/vi-a
(umask 077 && python -m job_scout skills report > private/vi-a/demand.md)
```

Other category IDs are `statistics`, `research`, `physics`, `instrumentation`, `modeling` and `scientific_software`. Report output contains application links and private cohort counts. Keep it under the ignored private directory. Explain shows the strongest observation per posting including context, source ID, original spelling, excerpt, confidence and rule version.

## Repository findings and design

- The provider-normalized body lives in SQLite `jobs.posting` JSON. This is the available description, not necessarily the original HTML. Most providers flatten lists and headings. Original terms and excerpts refer to this stored text. The market snapshot uses one SQLite read transaction with URI read-only and query-only enabled. It bypasses the writer lease and migration path. No tables, caches or services are added.
- Active means zero misses on active public boards. The latest daily run must be complete. This reflects the local registry, not a fresh availability check. `registry.link(persist=False)` supplies existing canonical groups. Use the longest usable active description with the lowest ID breaking ties. Union active discovery tags and platforms. Count official employers and count each group once globally. Untagged jobs contribute to global demand only. Joining platforms to a group indicates where the job appears, not which copy contains a literal phrase.
- `daily.available` suppresses tracked groups and uses stored assessments. The existing expansion practical screen applies to those recommendations using normal settings and the latest scan time. Unverified authorization can remain. These cohorts depend on current settings and decisions, so reproducing totals requires the same database and settings.
- The fit-v3 path uses `refined_fit` and separate practical screening. Existing ranking term matches are profile-oriented and do not retain per-skill source spans. VI-A reuses selected aliases and keeps its own versioned, profile-independent recognition rules. No experimental candidate, CV text, CV ID, lead feedback or technical profile evidence enters extraction. Profile defaults feed only the existing suitability settings. A CV ID is an application reference, insufficient evidence of competence.
- Extend `skills/extract.py` with cluster terms, explicit aliases, ambiguity guards and regression cases. Change VERSION when semantics change. No implicit family expansion. For example, PyTorch never generates Python. Domain, method and tool families describe the concept independently of requirement strength.
- The winning occurrence per posting and concept is required, preferred, requested or context in that order. Duties, example lists and qualifications without clear force can count as requested. The first equal-strength match supplies evidence. Context is excluded. Confidence describes rule specificity, not a statistical estimate. Eligibility, credentials and years are never separate skill tokens. A technical mention alongside experience constraints does not imply learning it satisfies the role.
- Exclude blank, short and apparently cut-off descriptions from analyzed denominators. Report them separately. Length and ending tests cannot establish completeness. Mandatory shares use all active postings and can understate demand with missing data. Coverage measures detection, not accuracy. Generic methods, product marketing, section boundaries, mixed lists, foreign languages and missing synonyms remain limitations.
- Balanced demand is the mean of within-employer usable-posting rates including zeroes, recalculated within each category. Largest share is the top employer's fraction of matching postings. A single tagged job can connect several areas. Broad category presence alone is weak evidence of independent demand.
