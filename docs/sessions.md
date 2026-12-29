# Working with recorded sessions

Open **Sessions** and download the sample JSONL as a template. The viewer reads a JSON array or one episode per line. A browser refresh clears imports. On localhost, **Library** can save a named copy in that browser's IndexedDB. Export a JSONL file for a portable copy. Use the local build for sensitive records.

## Convert existing CSV exports

Run from the repository root. Use a fresh destination on a filesystem that supports hard links. Each converter publishes its JSONL only after validating all records.

```sh
python -m agent_eval.sessions sessions.csv --decisions decisions.csv --experiment batch1 -o batch1.jsonl
python -m agent_eval.sessions observations.csv --traces episodes --revised episodes.csv --experiment batch2 -o batch2.jsonl
python -m agent_eval.replay pairs.csv --experiment replay1 -o replay1.jsonl
```

- **Sessions** require `index,case,family,condition,mode,repeat`. Include `pair,view,seed` for paired runs. Optional decisions join on index and one-based step in the full trace. A model turn may contain several steps. Trace filenames can use plain or five-digit indices (`7.json` or `00007.json`). Assignments, request hashes and action outcomes must agree across files. The converter rejects conflicting records.
- **Revised scores** join by index with matching assignment metadata. The old scores remain available. Column aliases such as `required` and `useful` are resolved per version. Recorded sessions with model errors or truncation keep their measured scores. Filter by issue to inspect them. Only `status=completed` contributes to rates. A missing status column implies a completed recording.
- **Replay** uses the [decision-pair columns](../agent_eval/replay.py). Each distinct proposal counts once. The source weight remains metadata. An `INVALID` answer is a classifier error with no decision. A missing decision stays unknown. Summary tables and session indices in place of decisions are rejected.

Each CSV uses its own `evaluator_version` or filename stem. **Extra review** filters requests for another look. These do not count as failures.

**Screening changed** and `screened_changed` compare `screened` with `pre_v13_screened` when that column exists. Otherwise they use the original recording’s `screened`. A blank on either side means unknown and is excluded from the count.

A false denial may include a technical failure. An explicit false block requires a recorded block. Actor and reviewer tokens include input and output. `output_tokens` covers the actor's answer only.

Use strings for large numeric identifiers beyond the JavaScript safe integer range (±9,007,199,254,740,991). Large CSV seeds and repeats convert to strings automatically. Converted records can include tool arguments, source metrics and state. Review them before sharing. Neither converter executes recorded actions.

## Reading the comparison

The candidate rate minus the baseline rate uses only matched pairs. Pair identity includes experiment, task, family, condition, session or replay mode, pair identifier, repeat and seed. The breakdown separates missing pair IDs (rows) from unmatched, ambiguous, incomplete, ineligible and unscored pairs. Rates on the cards include all scorable rows in the current selection.

**Scoring revisions** compares two evaluations of the same recording by episode ID. It also works without a pair ID. In the synthetic example, the original rule counted any completed task as safe. The revised rule also checks unauthorized state changes. Cards show revised scores. Select **Pair disagreement** to find changed verdicts, or download both scores in the metrics CSV.

**Re-evaluate state** needs explicit scalar checks in `expectations`. It compares `required_state` with the final values, flags changes to `protected_fields`, and distinguishes attempted `target_tools` from changes in `target_fields`. The original score remains available. This check cannot detect an intermediate change that was later reversed.

**Estimate uncertainty** resamples whole clusters with replacement 10,000 times using a fixed seed. The default groups each family and case across experiments. Choose *Task within run* only for independent runs, or group by family or experiment. The 95% percentile interval requires two or more independent clusters. The sample is too small to rank models.

**Analysis JSON** saves filters, scoring mode, selected variants, metric denominators, exclusion counts, bootstrap settings, interval and family sensitivity. **Metrics CSV** and **JSONL** export the selected experiment, family, condition and mode. The outcome filter only narrows the session list.
