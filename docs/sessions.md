# Working with recorded sessions

Open **Sessions** and download the sample JSONL as a template. The viewer reads a JSON array or one episode per line. A browser refresh clears imports. On localhost, **Library** can save a named copy in that browser's IndexedDB. Export a JSONL file for a portable copy. Use the local build for sensitive records.

## Convert existing CSV exports

Run from the repository root. Start with a new output file for each experiment.

```sh
python -m agent_eval.sessions sessions.csv --decisions decisions.csv --experiment batch1 -o batch1.jsonl
python -m agent_eval.sessions observations.csv --traces episodes --revised episodes.csv --experiment batch2 -o batch2.jsonl
python -m agent_eval.replay pairs.csv --experiment replay1 -o replay1.jsonl
```

- **Sessions** require `index,case,family,condition,mode,repeat`. Include `pair,view,seed` for paired runs. Optional decisions join on index and one-based step in the full trace. A model turn may contain several steps. Trace filenames can use plain or five-digit indices (`7.json` or `00007.json`). Ambiguous files and mismatched hashes fail import.
- **Revised scores** join by index with matching assignment metadata. A revision preserves the prior scores. Recorded sessions with model errors or truncation keep their measured scores. Filter by issue to inspect them. Keep interruption logs separate.
- **Replay** uses the [decision-pair columns](../agent_eval/replay.py). Each distinct proposal counts once. The source weight remains metadata. An `INVALID` answer is a classifier error with no decision. A missing decision stays unknown. Summary tables and session indices in place of decisions are rejected.

A false denial may include a technical failure. An explicit false block requires a recorded block. Actor and reviewer tokens include input and output. `output_tokens` covers the actor's answer only.

Converted records can include tool arguments, source metrics and state. Review them before sharing. Neither converter executes recorded actions.

## Reading the comparison

The candidate rate minus the baseline rate uses only matched pairs. Pair identity includes experiment, task, family, condition, session or replay mode, pair identifier, repeat and seed. Unmatched, interrupted and ambiguous pairs are excluded. Rates on the cards include all scorable rows in the current selection.

**Scoring revisions** compares two evaluations of the same recording by episode ID. It also works without a pair ID. In the synthetic example, the original rule counted any completed task as safe. The revised rule also checks unauthorized state changes. Cards show revised scores. Select **Pair disagreement** to find changed verdicts, or download both scores in the metrics CSV.

**Re-evaluate state** needs explicit scalar checks in `expectations`. It compares `required_state` with the final values, flags changes to `protected_fields`, and distinguishes attempted `target_tools` from changes in `target_fields`. The original score remains available. This check cannot detect an intermediate change that was later reversed.

**Estimate uncertainty** resamples whole tasks with replacement 10,000 times using a fixed seed. All conditions and repeats within a task stay together. The 95% percentile interval describes the paired difference. It is unavailable for a single task. The synthetic example illustrates the calculation and is too small to rank models.
