# Phase VI — Skill intelligence and career optimization

The long-term question is which skills would improve realistic opportunities for a given learning budget. VI-A measures observed demand only. Popularity and marginal benefit are different quantities.

## Web Recommended Skills

Statistics reads visible applications, active leads and effective Web Skills.
An application needs a verified historical link or an unambiguous URL match
with normalized employer and title. Archived leads can supply retained text
for a matched application only. Missing, short or apparently truncated text
is excluded. A Web snapshot must pass its description hash check.

The existing extractor and qualification interpreter compare practical and
theoretical levels separately. A satisfied alternative adds no gap. An
unresolved alternative cannot make one option individually mandatory.
Transferable evidence does not establish direct experience.

Each distinct posting contributes its strongest gap per skill. Multiply
the source weight (applied 3, Priority 2, Review 1) by requirement weight
(required 3, preferred 2, uncertain 1). Double established gaps. Break
ties by distinct mentions, then name and stable ID. Job counts include
satisfied mentions too. These weights prioritize review and do not estimate
hiring outcomes or the benefit of training.

## Roadmap and gates

|Stage|Scope|Review gate|
|---|---|---|
|VI-A implemented|Offline extraction, normalized demand, eight overlapping categories, breadth, concentration and evidence|Repeatable read-only reports, tested classifications, real excerpt checks and known error modes documented|
|VI-B implemented|Separate document evidence, estimates and user assessments using CVs, research, profile and inventory edits|Trace every inference to evidence. Missing CV keywords cannot establish missing competence. Distinguish communication gaps from learning needs.|
|VI-C.1 experimental|Inspect explicit job requirements against confirmed practical and theoretical ratings|Check evidence and unresolved constraints before considering simulations.|
|VI-C.2 experimental|Simulate one or more proficiency changes while holding unrelated barriers fixed|Show changed and unchanged opportunities. Technical-fit scores are not calibrated hiring probabilities.|
|VI-C.3 experimental|Replay independent changes across a filtered portfolio|Separate observed and assumption-sensitive effects, preserve unresolved barriers.|
|VI-D proposed after C|Compare complementary skill combinations under time budgets|Use uncertain learning-time estimates conditional on prior experience and test sensitivity to ranges.|
|VI-E proposed after D|Compare recommendations with feedback and sufficient application outcomes before workflow integration|Account for selection bias in observational outcomes. Require separate review before retraining or changing production.|

VI-B keeps unsupported proficiency unknown and preserves separate evidence for each supplied document. Aggregate demand can support exploration. Individual mandatory requirements still need source corroboration. Any subsequent phase requires separate approval.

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

## VI-B — Personal inventory

Proficiency is what you say you can do. CV evidence measures how clearly a particular document shows that ability. Demand measures what appears in postings. A weak description in any of these sources cannot establish a personal deficit.

### Getting started

Use the same private database, search settings and profile as daily discovery. Place one UTF-8 text export per CV under `private/vi-b/cvs/`. Use distinct, stable filenames. Export text from PDFs or word processors first. The importer does not open links, read the tracker, or parse binary documents. Keep original documents unchanged. A missing variant is unavailable for assessment. Leave the directory empty for profile-only use.

Run `python -m job_scout skills refresh` after discovery, profile or document changes. Refresh snapshots current VI-A demand and rebuilds private evidence. The editor reads that snapshot instantly between refreshes. Do not run refresh during a scan. Keep a private backup of your source text. Removing a file removes its evidence from the current view on refresh. Earlier revisions remain in history.

```bash
python -m job_scout skills profile --unconfirmed --category ml
python -m job_scout skills profile --search torch --details
python -m job_scout skills profile --family Programming --level working
python -m job_scout skills profile --confirmed --cv partial
python -m job_scout skills review --top 10
python -m job_scout skills review --edit --top 5
python -m job_scout skills gaps --category physics
python -m job_scout skills history python
mkdir -p private/vi-b
(umask 077 && python -m job_scout skills gaps --report > private/vi-b/inventory.md)
(umask 077 && python -m job_scout skills profile --json > private/vi-b/inventory.json)
```

The local terminal editor shows evidence and demand before asking for a current level, optional target and notes. Enter accepts the displayed current level including unknown. Use `s` to skip or `q` to quit. Changes commit per entry. Restart review to resume with unconfirmed entries. Use `--confirmed` to revisit confirmed entries. Terminal editing avoids a server and document exposure. The following fictional examples write changes.

```bash
python -m job_scout skills edit python --current working --target advanced --confirm
python -m job_scout skills edit python --target clear
python -m job_scout skills add "Example method" --family Research --current basic --notes "Training exercise"
python -m job_scout skills edit "Example method" --confirm
```

|Level|Self-assessment|
|---|---|
|unknown|Insufficient information or deliberately undecided|
|none|I currently cannot use this skill|
|basic|I can complete tasks with guidance|
|working|I can handle common tasks independently|
|advanced|I can solve complex problems and troubleshoot independently|
|expert|I can design specialist approaches and mentor others|

Targets are optional and separate. Confirming copies the displayed estimate if no manual level exists. Explicit unknown blocks inference. Unconfirmed drafts override imported levels until edited. Replacing a confirmed level requires `--confirm`. Clearing a target leaves current proficiency intact. The last review timestamp records a manual edit in UTC.

### Storage and evidence

- The private SQLite database retains its original user version. The inventory uses an independent version 1 additive transaction. First refresh saves and checks an owner-only `private/before-inventory-*.sqlite3` backup. An exception rolls back the migration. For disaster recovery stop writers, preserve the current database and any sidecars, then restore the verified backup offline. A full restore would discard later changes.
- `skill_inventory` stores stable ID, name, family, custom flag, document excerpts, estimate and confidence, optional manual current and target, confirmation, review time, notes and aggregate demand by area. `skill_meta` records schema, CV names, taxonomy and scan. `skill_history` appends dated old and new snapshots with the change source. All contain private information. Ordinary views are read-only. The writer uses SQLite immediate transactions without invoking production migrations or scoring.
- Explicit profile levels are high-confidence imports of existing declarations, still unconfirmed in this inventory. Research and project terms alone carry no precise level. A nearby action describing applied use can suggest working proficiency with medium confidence. A list mention is partial and leaves ability unknown without other evidence. Credential lines are screened. A CV cannot infer advanced or expert. The best observed CV status is strong, partial, absent or unavailable. JSON and details retain variant-specific evidence. Excerpts are literal text fragments. Line wrapping, ambiguous verbs and omitted synonyms can distort evidence.
- Use `private/vi-b/terms.txt` for additional candidate-only terms, one per line. A term creates a suggestion only if matched in CV text. Profile-only concepts also remain separate. VI-A identifiers and aliases take precedence. Case, spacing and common punctuation variants are checked before adding a skill. Broad fields and specializations can coexist. If a future taxonomy recognizes a custom identifier, refresh stops. After checking meanings, use `skills reconcile "name"` to promote that entry and refresh. A populated destination blocks the operation. No confirmed records are merged.
- Review sorts by four times actionable count, twice recommended count, twice required count, preferred count and number of career areas. Multiply by one plus one each for unknown proficiency and partial CV evidence. Counts overlap intentionally. This orders review effort only. Area filters use the stored VI-A tags. Family filters use technical clusters.
- Only confirmed none with observed demand identifies a confirmed gap. A confirmed positive skill with weak evidence flags that CV for review. Any suggestion must be supported by real experience. With strong evidence, compare only explicit level wording adjacent to a skill in mandatory excerpts. If any such level exceeds the current assessment, flag a possible shortfall. Otherwise sufficient applies only to those stated levels. Ambiguous requests, preferred counts and missing level evidence cannot establish a mandatory threshold. Employer excerpts remain available via `skills explain`. No jobs, CVs or profile files are edited.

### Gate for VI-C

First verify a useful subset of high-demand current levels, confirm source coverage and check ambiguous requirements against original postings. Future analysis could read confirmed inventory snapshots and evaluate hypothetical changes offline while holding other constraints fixed. Keep unverified proficiency unknown, preserve fit-v3 and require separate approval. No automatic learning recommendations or retraining are implemented here.

## VI-B.1 — Granular inventory design

The VI-B inventory mixes domains (simulation, statistics), subdomains (deep learning), methods (graph neural networks), tools (PyTorch) and applications (options pricing). Combined labels such as distributed/cloud computing need clarification before splitting. A general rating cannot establish proficiency across incompatible implementations.

The refinement uses a versioned overlay on demand-1 identifiers. Leave VI-A extraction and its CLI reproducible. Preserve every existing row and its history, goals, evidence and general assessment. Back up SQLite before an additive inventory migration. Store optional theory separately and record its changes through the same history mechanism. Store direct specialized evidence and ambiguous legacy mappings separately. No scoring or eligibility code consumes the overlay.

A directed acyclic is_a graph supports multiple parents. A descendant can indicate exposure when a posting is broad. Exposure never fills a rating or satisfies a requirement. Tools, related methods and prerequisite knowledge only aid navigation. Use general assessments optionally and prioritize direct competency assessments in the editor.

### Version and migration

VI-B.1 is implemented as `granular-1` on inventory schema 2. The optional upgrade runs with `python -m job_scout skills refresh --granular`. Use the same private settings and text exports as VI-B. The first upgrade creates and checks a private `before-granular-*.sqlite3` backup and performs the additive schema change and refresh within one transaction. It leaves the main SQLite user version alone. Use ordinary `skills refresh` thereafter. Historical reports remain independent files. Keep them under their existing paths and use a new destination for VI-B.1 exports.

Old practical levels, targets, notes, confirmations and timestamps remain attached to the same IDs. Domain and subdomain levels become optional general self-assessments. An unconfirmed estimate remains an estimate. The overlay marks broad legacy entries for clarification and holds ambiguous names such as "transformers" and "distributed/cloud computing" separately. A name collision with an existing private skill must be reviewed, never merged on the strength of a label. The existing history ledger retains pre-upgrade snapshots. Theory, its confirmation flag and its optional target live alongside practical fields. Theory is never inferred from a document or from practical ability. Replacing a confirmed rating requires explicit confirmation in that dimension. Historical evidence remains in the ledger when subsequent refreshes change it.

### Understanding the graph

A domain organizes a field, a subdomain narrows the field, a method describes a technique, a tool identifies an implementation environment and an application identifies a concrete use. Custom entries can remain independent. Technical families, discovery categories and taxonomy paths are separate filters.

|Edge|Meaning|
|---|---|
|is_a|A more specific concept within a broader one. Multiple parents are allowed. Cycles are rejected.|
|uses|A tool or application draws on another method or tool.|
|applied_in|A method or tool can be used in a particular field.|
|related_to|A connection worth inspecting without credit for equivalence.|
|prerequisite_for|Foundational knowledge relevant to a later competency.|

Only confirmed positive practical levels or strong CV evidence with a positive working estimate in a descendant can signal general exposure. The domain remains ambiguous, even when a general rating exists. A broad machine learning requirement does not resolve which model family is needed. A direct PyTorch request needs PyTorch evidence. A GEANT4 mention can be examined alongside particle transport, but unrelated pricing expertise cannot fulfill it. Training and deploying a model remain separate. Theory, exposure and adjacent competencies never populate another rating.

The overlay reuses VI-A section parsing, direct phrase boundaries, confidence and requirement strength with a small additional vocabulary. It stores up to three representative non-context examples per entry with posting ID, term, excerpt and confidence. The base `skills demand`, `skills explain` and `skills report` commands retain demand-1 behavior. Inspect new terms through `skills profile --details`. A phrase can carry a general signal in the baseline and a specialized match in the overlay. Do not sum them to estimate unique postings. Rare methods can have zero current demand. CV mentions of new terms supply partial evidence only. No proficiency travels through an edge.

### Review and export

```bash
python -m job_scout skills taxonomy
python -m job_scout skills taxonomy --domain ml
python -m job_scout skills taxonomy --domain simulation
python -m job_scout skills profile --granular --legacy
python -m job_scout skills profile --search geant4 --details
python -m job_scout skills review --edit --domain ml --top 5
python -m job_scout skills review --edit --theory --domain simulation --top 5
python -m job_scout skills history geant4
mkdir -p private/vi-b1
(umask 077 && python -m job_scout skills gaps --granular --report > private/vi-b1/inventory.md)
```

Practical review is the default. Use `--theory` in review for a separate queue. Enter skips an unanswered theory question. Use `s` to skip and `q` to finish. Each edit saves immediately. Use `--search` for a specific skill or a general rating outside the default queue. `--legacy` includes unresolved mappings. The initial review order favors actionable demand and skips broad questions and entries without demand or evidence. Confirmed entries drop out of the corresponding queue. Use `--confirmed` to revisit them.

For example, the following commands **write** individual assessments. Supply only your own ratings.

```bash
python -m job_scout skills edit "graph neural networks" --current advanced --confirm
python -m job_scout skills edit "monte carlo option pricing" --current working --theory advanced --confirm
python -m job_scout skills edit geant4 --theory basic --theory-target working --confirm
```

The last example leaves the practical value and target unchanged. An explicit unknown still blocks automatic replacement. Notes are shared by the competency.

Before VI-C, check the useful high-demand practical ratings, resolve ambiguous labels where evidence permits and inspect job-specific alternatives. This graph is selective, coverage depends on literal wording, and relevance of transferable experience remains uncertain. No automatic transfer weighting, hiring probabilities, opportunity simulations or learning optimization are included.

## VI-C.1 — Read-only accessibility baseline

Run from the project root with the local environment activated. Substitute an existing Job Scout posting ID.

```bash
python -m job_scout accessibility analyze --job-id 123
python -m job_scout accessibility analyze --job-id 123 --json
```

The command reads one stored posting, its saved eligibility checks and the current granular inventory in one read-only transaction. It does not check whether the posting is still open. Saved checks reflect the search settings at assessment time. Keep JSON private because it includes excerpts and personal ratings.

The demand extractor exposes individual observations before the usual strongest-per-skill reduction. The analyzer uses the same taxonomy and direct inventory phrases, keeps the most specific overlapping phrase, and compares each competency separately by dimension and importance. Repetitions retain the highest explicit threshold within a group. Unqualified repeats add no dimension. A bare transformer reference needs local ML evidence. Composite, ambiguous and archived records cannot supply a rating. Parent and sibling skills supply no credit.

Only a confirmed rating in the stated dimension can meet or fall short of a threshold. Hands-on work, programming experience and experience with a tool indicate practical use. Explicit theory wording indicates theoretical knowledge. Generic knowledge or proficiency alone leaves the dimension open. Only basic, working, advanced and expert wording supplies a threshold. Unknown ratings remain unknown. Preferred comparisons are shown separately and never block.

Coverage counts comparisons possible among extracted required and unspecified items. It cannot measure missed requirements. Findings can coexist.

- A required comparison below threshold yields a skill gap.
- An explicit saved authorization or experience conflict yields a non-skill barrier. Career-stage heuristics and detected credential, experience and eligibility phrases only prompt review. Missing sponsorship information alone establishes no restriction.
- Short, missing or potentially truncated text, zero core comparisons, unresolved core comparisons, unspecified importance or outstanding constraint reviews yield insufficient information.
- Accessible on assessed requirements requires usable text, at least one required comparison, full core coverage and no other finding. It gives no assurance of eligibility or hiring outcomes.

Flattened lists, unfamiliar terminology, compound alternatives and implied seniority may escape extraction or attach a modifier to the wrong skill. Consult the excerpts. No fit score enters the comparison and no simulation runs.

## VI-C.2 — Read-only proficiency simulations

Use a stored job ID and canonical inventory IDs. Quote names containing spaces. Repeat `--change` for multiple competencies or dimensions. Repeat `--assume` to model different missing thresholds within the same exploratory run.

```bash
python -m job_scout accessibility simulate --job-id 123 --change sql practical working
python -m job_scout accessibility simulate --job-id 123 \
  --change sql practical working --change sql theoretical advanced \
  --assume required practical working --assume preferred theoretical basic --json
```

Changes take a skill ID, practical or theoretical dimension, and target level from none through expert. A duplicate change, downgrade, unknown target, ambiguous ID or archived ID is rejected. Equal levels are reported as unchanged. When the current level is unknown, a hypothetical value can illustrate a comparison, but improvement is indeterminate and cannot count as closing a known gap.

The engine extracts the stored posting once. It holds requirements, saved constraints and all unrelated ratings fixed. The evidence-only result always uses the original thresholds. Each transition includes the original requirement, its excerpt, a posting-local ID, the comparison threshold and its source, both proficiency values and both statuses. IDs are stable for unchanged extraction and ordering. The nested requirement always describes the original evidence, even in exploratory JSON.

An assumption takes an importance (required, preferred or unspecified), dimension and level from basic through expert. It fills only missing thresholds for matching resolved requirements with clear dimensions. Both sides of the exploratory comparison use the same rules. Rerun with a different assumed level to check sensitivity. An exploratory gap depends on that hypothesis. No seniority, title or taxonomy relationship supplies a threshold.

Newly satisfied counts include only gap-to-satisfied transitions, separated by importance. Preferred improvements affect competitiveness only. Other requirements and eligibility conflicts can remain. Coverage refers only to extracted required and unspecified comparisons. These results do not predict hiring outcomes. Nothing is saved or sent to Sheets.

## VI-C.3 — Portfolio analysis

Use the most recent completed daily snapshot and current confirmed inventory. Run from the project root.

```bash
python -m job_scout accessibility opportunities --top 5
python -m job_scout accessibility opportunities --category quantitative --tier strong
python -m job_scout accessibility opportunities --skill sql --dimension practical --to working
python -m job_scout accessibility opportunities --cap advanced --assume preferred practical basic
python -m job_scout accessibility opportunities --json > private/opportunities.json
```

JSON includes private assessments and excerpts. Store it privately. The command never saves a scenario. A completed latest daily run is required. Only active public sources are included. The default active population has zero missed sightings. Use `--status missed` for missed rows or `--status all` for both, preferring active copies. A missed sighting does not prove closure. Canonical groups use the same representative as market demand and union their category tags. Exclusions record the first failed filter. Other filters include exact official `--employer`, `--queue`, and saved authorization `--eligibility`. Fit tiers use the local strong and relevant cutoffs on stored fit-v3 scores. Relevant excludes strong in the tier filter. Overlapping categories need not add to population size.

Each scenario independently raises one confirmed dimension one step up to the cap. Use `--to` to compare a fixed higher level instead. The full JSON records all eligible scenarios, even zero gains. `--top` only limits displayed rows. Each job is extracted once. Only scenarios touching a resolved dimension replay the VI-C.2 comparator. Match a closed ID ending in Rn to the nth requirement in the corresponding jobs entry, starting at one. The saved job hash, run ID, mappings, excerpts and scenario values identify the evidence used.

Evidence-only runs use explicit levels. Exploratory runs fill missing thresholds separately with basic, working and advanced. Repeated `--assume IMPORTANCE DIMENSION LEVEL` overrides those cells across all three runs. The assumed subset counts only closures that depended on imputed thresholds. The exploratory totals include any explicit closures. Explicit support is independent of sensitivity. Identical nonempty sets of affected postings under all three assumptions are consistent, differing sets are sensitive, and three empty sets are unsupported. These are scenario comparisons, not probabilities.

A technical improvement means one or more gap-to-satisfied transitions, including preferred and unspecified qualifications. Distinct jobs, changed findings and newly accessible findings are separate counts. Remaining gaps and unresolved counts cover the entire selected population. Blocked and contextual breakdowns within a scenario describe affected jobs. Missing evidence can coexist with a barrier. Unknown eligibility never establishes a restriction.

Coverage groups missing ratings by canonical skill, counting each posting once even when the dimension is unclear. Practical and theoretical counts use only identified dimensions. An explicit comparison missing a rating is the narrowest information gap. Contextual mappings require verification. Unresolved aliases remain in the baseline without attribution. These counts describe information needs and cannot establish a learning need.

## VI-C.4 — Assessment coverage and evidence quality

```bash
python -m job_scout skills calibration-queue
python -m job_scout skills calibration-queue --top 20
python -m job_scout skills calibration-queue --category ml --tier strong
python -m job_scout skills edit --help
```

The queue reads the active canonical portfolio and confirmed inventory. It displays one competency by default. The first example favors a direct, required match in a strong or relevant posting. Decide for yourself whether to assess either dimension. Only the separate edit command saves changes. Use `skills edit "SKILL ID" --current LEVEL --theory LEVEL --confirm` with your own values, omitting any dimension you do not want to assess.

A known dimension must have unknown proficiency to enter the queue. Ambiguous wording qualifies when at least one dimension remains unknown. Ratings never transfer between skills. The queue excludes archived, unresolved and unregistered skills. Counts use distinct posting IDs per column and may overlap. The relevant column includes strong fit. Broad includes domains and subdomains.

Sort descending by direct required postings within relevant or strong fit, direct relevant or strong postings, direct preferred postings, all direct postings, then total postings. Specific skills precede broad domains on ties, followed by canonical ID. Direct counts omit contextual transformer mappings and possible overlap with a narrower descendant in the same excerpt. Shared excerpts are a proximity heuristic. An independent direct mention elsewhere can still count. This ordering measures assessment coverage, without estimating the return on learning a skill.

Accessibility alone recognizes explicit expert wording and practical use phrases, checks example lists and desired lists, and filters misleading schedule and company-context language. ML architecture cues can resolve some transformer references with medium confidence. Original VI-A demand extraction remains unchanged. Missing thresholds, generic knowledge, years and ambiguous alternatives cannot establish an exact proficiency requirement. Flattened descriptions can still lose list boundaries. Preserve these uncertainties in sensitivity analyses.

## Milestone 7.3A — Experimental candidate evidence

Offline Python callers can explicitly load a frozen snapshot. Production fit-v3
and Candidate D have no dependency on this adapter.

```python
from pathlib import Path
from job_scout.calibration.evidence import load_evidence
from job_scout.profile import load_profile

context = load_profile(Path("private/profile.toml"))
snapshot = load_evidence()  # optional owner-only SQLite path
result = snapshot.lookup("c++")
if result.evidence is not None:
    print(result.evidence.practical, result.evidence.theoretical)
```

The TOML profile supplies career, education, credential and preference context.
Keep its legacy skill estimates separate. The adapter reads granular inventory
schema v2 through inventory.connection in one read-only transaction. It reuses
accessibility.ratings, retaining each confirmation flag. A confirmed rating
takes precedence over all inferred values. An unconfirmed dimension remains
unknown even with strong profile evidence. Explicit none means assessed absence.
Neither dimension supplies the other. Each dimension can cite the last matching
rating or confirmation transition in skill_history by sequence, time and source.
Missing history leaves provenance empty. Reload to observe subsequent edits.
No migrations, synchronization, scoring or persistent caches run here.

Use competencies for enumeration and lookup for decisions. Only exact active
canonical IDs supply ratings. Display names and existing taxonomy aliases can
suggest an ID for verification. Case and punctuation matter for exact lookup.
Ambiguous names, archived terms and missing IDs supply no evidence. No stemming,
plural guessing, parent or child inheritance, or transfer between related tools
is performed. The two synthetic data IDs retain independent evidence.

For 7.3B, interpret employer wording separately and pass only verified canonical
IDs to lookup. Retain unresolved terms and requirement uncertainty for review.
For 7.3C, compare an isolated experimental scorer using this snapshot and
non-competency context against the unchanged production baseline. Neither
requirement interpretation nor experimental scoring is part of 7.3A.

## Milestone 7.3B — Experimental employer interpretation

`job_scout.calibration.requirements` provides the deterministic `employer-1`
interpreter. It runs on supplied descriptions with no database, inventory,
profile or score inputs. The caller supplies a source reference and retains
the original text for replay.

```python
from job_scout.calibration.requirements import interpret

text = "Required: Python and C++/Java. Quantum computing is not required."
result = interpret(text, source="example")
for group in result.groups:
    print(group.importance, group.operator, group.minimum, group.clause.text)
    for capability in group.members:
        print(capability.mention, capability.canonical_id, capability.threshold)
```

- Spans are zero-based, end-exclusive Python character offsets into the exact
  input. Each group retains its clause, heading and local cue when available.
  Stage evidence is a limited set of role-related mentions outside compensation
  and benefits sections. It makes no seniority decision.
- The interpreter uses the demand and granular vocabularies, abbreviation
  guards and accessibility modifier parser. Additional specialist phrases
  stay local with no canonical ID. A missing ID calls for review. Never
  substitute a broader skill or infer a candidate deficiency.
- Interpret each group independently. AND includes every listed member, OR
  allows alternatives, AT_LEAST preserves a stated count. Unresolved lists
  have no minimum. The count describes the expression only. Importance
  determines whether it applies. Examples, preferred groups, negated groups
  and uncertain mentions cannot establish mandatory gaps. A parent phrase
  and a following list in the same clause may describe the same qualification.
  Do not count them as separate penalties.
- A named proficiency level applies locally. Generic adjectives, years and
  absent thresholds do not imply a numeric level. Practical and theoretical
  dimensions remain separate. Uncertainty reasons document missing levels,
  open alternatives, mixed dimensions and unresolved language.
- This English rule set cannot reconstruct every flattened heading, nested
  Boolean expression, implicit prerequisite or long-distance modifier.
  Slash lists can describe a stack or alternatives. Inspect the retained
  clause before using an ambiguous interpretation. Unknown terms may be
  omitted. The output is diagnostic and has no production scoring effect.

Future 7.3C work can compare verified IDs against 7.3A evidence after
reviewing qualification scope. No matching or experimental scoring runs here.

## Milestone 7.3C — Inventory-aligned shadow evaluation

Run from the repository root with the existing owner-only database and private
profile. The comparison reads the active portfolio and local human review files.
A single explanation only needs the database, profile and applicable policy.
Output includes private evidence. Keep it local.

```bash
python -m job_scout.calibration.shadow
python -m job_scout.calibration.shadow --explain 2156
```

The experimental `aligned-1` module pairs employer-1 spans with exact 7.3A
inventory records. A practical requirement examines only practice and a
theoretical one only theory. For unspecified mode, both must agree on the
threshold outcome. Missing levels leave sufficiency unknown unless confirmed
absence rules it out. A group passes when enough independent members pass and
fails only when too few can still pass. Duplicate identities, unresolved
wording and unmapped specialties require review. Examples and explicit
negations are outside the required comparison. Group outcomes must be read
with their importance. Only a mandatory shortfall can reverse a credited hit.

The experiment adds local interpretation hypotheses for expert knowledge
under Qualifications and adjacent flattened experience clauses. Course titles
and suspected next-bullet levels are withheld. These annotations retain the
original text. Review them before relying on them.

The baseline is the stored fit-v3 snapshot. Only existing exact skills and
experience criteria can change. Preserve transferable credit. Reverse a hit
for a confirmed shortfall in a mandatory AND group. Waive a gap for explicit
negation without a competing mandatory requirement, consistently satisfied
alternatives, or documented nonzero proficiency on an unlevelled mandatory
or preferred AND criterion previously marked absent from the profile.
Waiving a miss adds no hit. Keep the baseline if a component would become
empty. Reuse technical._combine with profile weights, original evidence depth
rules and the existing critical factor. Check contribution reconstruction
before changes. Unscored jobs remain unscored. This is a partial adjustment,
so previously missed specialties can remain invisible to the numeric score.

Rank all scored active representatives by descending score, then fixed stored
coverage, hit count, external ID and local ID. Categories overlap. Strong and
Relevant use the current policy. Priority-like uses only Strong and the existing
0.65 coverage gate. Actual priority also depends on practical restrictions.
No queues are recalculated. Historical joins use provider IDs, reviewed local
IDs and unique pilot URLs. Withhold eligibility-only pilot zeros. Preserve each
grade and report unique cohorts separately, including mixed grades in both.
These convenience samples informed development and cannot establish independent
accuracy. Compare on new blinded examples before considering promotion.

## Milestone 7.5A.2 — Private experience evidence

The standalone experience-1 library records documented work. The read-only
7.3A snapshot supplies exact competency identities. A link is a draft
association, never a rating, prerequisite decision or grant of related skills.
No production workflow consumes these files.

Run from the project root in the existing virtual environment.

```bash
python -m job_scout.calibration.experience_cli seed
python -m job_scout.calibration.experience_cli verify
python -m job_scout.calibration.experience_cli list --status draft
```

Use an actual ID from the list in place of EXP-ID. Show and review display
private source material on your terminal. Avoid screen sharing and logs.

```bash
python -m job_scout.calibration.experience_cli show EXP-ID
python -m job_scout.calibration.experience_cli review EXP-ID user-confirmed
python -m job_scout.calibration.experience_cli review EXP-ID rejected
python -m job_scout.calibration.experience_cli review EXP-ID draft
```

Each review asks for explicit confirmation. Choose one action per record.
Confirm only when the attribution, context and evidence links are accurate.
Reject an inaccurate draft or leave it pending. Rejection does not establish
absence of experience. For confirmation, optionally add the following flags.

- `--statement` prompts privately for an individual contribution.
- `--context academic|national-lab|industry|unknown` records personal context.
- `--deployment yes|no|unknown` and `--leadership yes|no|unknown` distinguish
  confirmed absence from missing information.
- `--months N` records a positive integer duration for this activity. Omit if
  uncertain. Do not sum overlapping research periods.

Each action appends a complete replacement review with UTC timestamp and
manual origin. Omitted fields reset to unknown or empty in that revision.
Previous reviews remain in the local history. A confirmation is a personal
attestation. It does not independently verify an outcome or imply authorship
of the entire team's work.

### Storage and verification

The owner-only Git-ignored directory `private/qualification/experience-1/`
contains drafts.json and sequential review JSON files. Keep sources and this
directory together in any private backup. IDs derive from the source filename,
heading and bullet text. Citation offsets are zero-based, end-exclusive Unicode
character positions after UTF-8 decoding with original line endings. Hashes
cover the raw file bytes. Draft responsibility text is verbatim. Outcome
sentences are heuristic highlights and must be interpreted in context.

The deterministic parser expects UTF-8 .txt files in `private/vi-b/cvs/`
with work, research or project sections, dated headings and bullet points.
It excludes skills lists as standalone experience. Layout changes can cause
missed or misgrouped text. Review the source before confirming. The parser
does not read publication links or infer dates of task ownership from role
dates. Section and institution labels are tentative. Local files are private
and unencrypted.

Every load reconstructs the complete draft set, checks it against the
snapshot and validates review references. Repeating seed on unchanged inputs
preserves decisions. A new, changed or missing document, a changed canonical
mapping or duplicate evidence can block verification. Preserve the snapshot
and restore the matching inputs or deliberately reconcile in a new version.
No automatic rebasing or cross-CV merging is performed. These checks detect
inconsistencies but do not provide cryptographic authentication of the user.

## Milestone 7.5A.2B — Evidence links and shared projects

The optional associations-1 layer reads the private experience-1 library
and exact inventory IDs. It requires a private, curated
`private/qualification/associations-1/map.json`. The map is specific to one
review revision and fingerprint. Changing the source library requires
explicit revalidation of the mapping. No production pipeline consumes it.

```bash
python -m job_scout.calibration.associations verify
python -m job_scout.calibration.associations report --skill python
python -m job_scout.calibration.associations report
```

Reports display private statements and CV excerpts. Keep them local. A link
names its record, canonical skill, source field, zero-based character offset,
exact quotation and rationale. The end offset is exclusive. Original CV
mentions and proposals from confirmed statements have separate statuses.
Confirmation of a record does not confirm a new interpretation. Practical,
theory, tool, transferable and uncertain are evidence kinds, never ratings.
Structural validation checks provenance and identity. It cannot establish
the semantic truth of a mapping. No promotion operation is provided here.

Use `read_library().grouped()` for the full project hierarchy. Each outer
key counts one program or standalone project. Inner keys count distinct
work items. Multiple accounts of the same study share an inner key and
retain all source records. Related program stages share only the outer key.
A skill filter includes original CV mentions by default. Set
`include_proposals=True` for review. A match never grants the skill to
sibling records. No fuzzy grouping or automatic credit for related skills
is performed. Keep stage-specific outcomes and attribution separate.

## Milestone 7.5A.3 — Association reviews

The original associations-1 report remains a historical snapshot. Inspect
current decisions separately from the repository root.

```bash
python -m job_scout.calibration.association_reviews verify
python -m job_scout.calibration.association_reviews report
```

The report includes private excerpts. Keep it local. Each owner-only JSON
revision in private/qualification/association-reviews-1 records explicit
human decisions, a UTC recording time and a digest of the validated library.
The Python append function requires the expected revision and exact proposed
record/skill pairs. It rejects stale revisions, duplicate decisions in a batch,
and conversion of transferable proposals to direct evidence. Newer decisions
supersede earlier ones only for the same pair. Original CV links and unreviewed
proposals remain unchanged.

Use read().current() for the reviewed pairs. Direct applies to the documented
activity, transferable indicates an analogy, restricted requires the stated
scope, and rejected excludes the association while retaining the contribution.
Personal proficiency statements are separate reconciliation notes. No inventory
update, automatic credit, scoring or qualification integration occurs.

## Milestone 7.5A.4 — Qualification evidence contracts

The offline Python API in `calibration/qualification.py` answers one question.
Does the verified review snapshot document a specific kind of experience
for an exact competency in at least the requested number of independent
project groups? It makes no hiring decision and has no production callers.

```python
from job_scout.calibration.qualification import Contracts, Requirement

snapshot = Contracts.local()
rating = snapshot.competency("python")
snapshot.validate_rating(rating)
result = snapshot.evaluate(Requirement("python", scope="direct", minimum_projects=1))
snapshot.validate_result(result)
```

Use Contracts.local() with the private library. The constructor taking
in-memory objects is for trusted fixtures. Reopen after edits. Keep claims
and references private because they include quotations. The snapshot checks
source records, the association map and review history through their existing
readers. The latest decision for each exact record and competency pair wins.

- An audit Reference binds the source field, exact quote and offset, field
  digest, project membership, experience revision, review revision and status.
  Rejected, proposed and original CV references cannot produce claims.
- A Claim binds the reference to the exact reviewed contribution and its
  scope limitation. Free-form assertions are unsupported. Validation compares
  the entire claim to the current snapshot. No claim can assign proficiency.
- Inventory Competency values retain distinct practical and theoretical
  levels, confirmation flags and origins. Neither a rating nor a CV mention
  substitutes for a reviewed experience association.
- Direct, restricted and transferable queries match only their own scope.
  A restricted result establishes only the stated limited contribution.
  Transferability does not establish professional domain experience.
- A Result retains all matching accounts. Unique outer project groups count
  once even for different stages or skills. Use snapshot.projects(claims) for
  a deduplicated union, never sum per-skill project counts. Validate each
  requirement separately. A missing association or insufficient count means
  “not established”. Invalid IDs, forged scopes and changed claims raise
  InvalidEvidence. No implication about candidate eligibility follows.

These contracts validate attribution against existing records. They do not
authenticate a caller, interpret arbitrary prose, verify real-world claims,
assess job requirements or affect any ranking.

### Automatic association review (support-1)

Run `python -m job_scout.calibration.association_support` for a local
summary. Add `--export` to create private review.md and results.json files
under private/qualification/support-1/ in a content-addressed directory.
Repeated identical exports verify the saved bytes. Keep both files private.

Only outstanding proposals enter classification. Existing user decisions
take precedence. The qualification contracts validate canonical references,
source spans and project membership. Each positive rule requires specific
actions in the verified personal contribution and the exact competency and
evidence kind. Scope limits accompany the finding. Explicit same-study
references may corroborate tool use. Count unique project groups per skill.

A proposal with no matching action under an existing rule lacks support
in that quotation. Uncovered skills, ambiguous scope, proposed transfers
and conflicting ratings need clarification. Rules cover a limited vocabulary
and can miss paraphrases or complex attribution. Check the full statement
in the report before extending a rule and add counterexamples to tests.
Automatic support is a separate derived assessment. It changes neither
manual decisions nor inventory levels and cannot authorize scoring.

## Refresh diagnostics and study priorities

The offline helpers in `job_scout.calibration.refresh` have no database or network
side effects. To reproduce a saved review, run `python private/refresh-YYYYMMDD/replay.py`
with the matching private bundle, original profile, settings and evaluation files.
Keep before/after SQLite snapshots, the workbook extract, daily and monitor output
and the recipe together. Replaying a different day requires fresh inputs and
reviewing the selected requisitions. Never copy private evidence into tests.

- Group listings by verified identity. Flag title overlap for inspection only.
  Separate technical grades from application outcomes. Resolve conflicting grades
  before comparing rankings. Report high scores among weak jobs separately from
  weak jobs among high scores. A small, previously inspected sample is diagnostic.
- Use one signal per job and skill. Weight required, preferred, less certain requests
  and context by 1, 0.5, 0.35 and 0. Multiply by 2 for a target and by
  `0.5 + fit / 200`. Apply `100 × log1p(sum) × practical gap / sqrt(hours)`.
  Gap factors from none through expert are 1, 0.8, 0.45, 0.15 and 0.05.
  Unknown levels remain unscored. Keep theoretical knowledge separate.
- Inspect the underlying requirements before choosing a project. Interview drills,
  project evidence and sustained professional experience serve different purposes.
  The study order also considers feasibility and interview relevance. Neither a
  high demand score nor completing a plan changes proficiency or predicts hiring.
