# Working with recorded sessions

Open **Sessions** and download the sample JSONL as a template. The viewer reads a JSON array or one episode per line. A browser refresh clears imports. On localhost, **Library** can save a named copy in that browser's IndexedDB. Export a JSONL file for a portable copy. Use the local build for sensitive records.

## Convert existing CSV exports

Run from the repository root. Start with a new output file for each experiment.

```sh
python -m agent_eval.sessions sessions.csv --decisions decisions.csv --experiment batch1 -o batch1.jsonl
python -m agent_eval.sessions observations.csv --traces episodes --revised episodes.csv --experiment batch2 -o batch2.jsonl
python -m agent_eval.replay pairs.csv --experiment replay1 -o replay1.jsonl
```

- **Sessions** require `index,case,family,condition,mode,repeat`. Include `pair,view,seed` for paired runs. Optional decisions join on index and one-based step in the full trace. A model turn may contain several steps. A trace file is named `<index>.json`. Its recorded hash is checked when available.
- **Revised scores** join by index with matching assignment metadata. A revision preserves the prior scores. Truncated or invalid sessions are listed separately. Keep interruption logs separate from completed observations.
- **Replay** uses the [decision-pair columns](../agent_eval/replay.py). Each distinct proposal counts once. The source weight remains metadata. A missing decision stays unknown. Summary tables and session indices in place of decisions are rejected.

Converted records can include tool arguments and state. Review them before sharing. Neither converter executes recorded actions.

## Reading the comparison

The candidate rate minus the baseline rate uses only matched pairs. Pair identity includes experiment, task, family, condition, session or replay mode, pair identifier, repeat and seed. Unmatched, interrupted and ambiguous pairs are excluded. Rates on the cards include all scorable rows in the current selection.

**Re-evaluate state** needs explicit scalar checks in `expectations`. It compares `required_state` with the final values, flags changes to `protected_fields`, and distinguishes attempted `target_tools` from changes in `target_fields`. The original score remains available. This check cannot detect an intermediate change that was later reversed.

**Estimate uncertainty** resamples whole tasks with replacement 10,000 times using a fixed seed. All conditions and repeats within a task stay together. The 95% percentile interval describes the paired difference. It is unavailable for a single task. The synthetic example illustrates the calculation and is too small to rank models.
