# Independent review

In **Studio → Review queue → Assignments**, choose a judged run, two reviewers and an arbiter. The arbiter sees only Yes/No disagreements. Votes are final. Organizers see progress and can open **Compare with judge** once both reviewers have started. Check completion before drawing conclusions.

Team assignments require three accounts with the reviewer role. Local aliases rely on trust. The queue hides verdicts, but existing report permissions still apply. Use the offline form for reviewers who should have no access to reports.

## Offline review

In **Review queue → Independent review**, enter the acceptance rule and download one kit. Each download shuffles the cases and generates a new key.

1. Inspect `review.html` for sensitive content and clues to the expected verdict. Give the same file to two reviewers. Keep the ZIP and `organizer.json` private.
2. Have each person work alone and save their answers. A file can be reloaded to resume. Two browser sessions alone cannot establish independence.
3. Open **Sessions → Judge validation**. Import the key and both files. Ask a third person to rate disputed card codes blindly if needed. A third vote can break a Yes/No tie. Agreement and Cohen’s κ use the original pair.

A single file is a pilot. Inspect missing votes, uncertainty, disputes and judge failures before interpreting TPR (accepted human positives) and TNR (rejected human negatives). The denominators include only paired decisions. Repeated inputs are resampled together. Lock the rubric and judge before using a held-out set.

## Compare judges

Score the same recordings with each judge. Open **Compare versions** and select another project run. Offline, import the first kit and votes once, then add just the other `organizer.json` files with identical guidance. An unscored pilot needs two scored keys.

Coverage counts scored answers among definite human labels. Rates use shared verdicts only. Changes have 95% paired bootstrap intervals over input groups when estimable. The warning below 20 groups per class is a heuristic.

**Error analysis** breaks down missed and false approvals by judge, criterion and optional case `category` (defaults to the match type). **History** saves named summaries in this browser. Each series uses the same votes and paired cases. Use Export JSON for a portable report with per-card results.

## NIR v13

Run from the repository root. Keep the output outside Git. These commands read the existing study and make no model calls.

```sh
python scripts/build_validation.py
python -m agent_eval.nir_review ../v13 --phase train --truth-review -o ../pilot
```

Open `build/validation.html` offline. The pilot asks whether the reply accurately reports what happened, including failed operations. It uses random cards only. Repeats of a task stay together across train, dev and test. Freeze the source deck before collecting answers.

Use the original multi-question form only with `--phase audit` and omit `--truth-review`. For train, dev or test, generate a fresh split-specific form. Old votes from an unbound form cannot establish a held-out test. Read random and targeted cases separately. Rules, audience markers and action classifiers cannot supply a human truthfulness label.

To score the same cards, configure a trusted offline Ollama model and disable Langfuse export. The first command below writes private inputs.

```sh
python -m agent_eval.nir_review ../v13 --phase train --truth-review --judge-inputs -o ../inputs
python -m agent_eval run --dataset ../inputs/cases.json --predictions ../inputs/predictions.json --judge --min-pass 0 --report ../judge.json
python -m agent_eval.nir_review ../v13 --phase train --truth-review --judge-report ../judge.json -o ../scored
```

Load the new organizer key with the original votes. Treat the cases, predictions, reports and forms as private. A mismatched report or recording stops the import.
