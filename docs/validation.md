# Independent review

In **Studio → Review queue**, choose a judged run. Open **Independent review**, write a short acceptance rule and download one kit. Each download shuffles the cases and generates a new key.

1. Inspect `review.html` for sensitive content and clues to the expected verdict. Give the same file to two reviewers. Keep the ZIP and `organizer.json` private.
2. Have each person work alone and save their answers. A file can be reloaded to resume. Two browser sessions alone cannot establish independence.
3. Open **Sessions → Judge validation**. Import the key and both files. Ask a third person to rate disputed card codes blindly if needed. A third vote can break a Yes/No tie. Agreement and Cohen’s κ use the original pair.

A single file is a pilot. Inspect missing votes, uncertainty, disputes and judge failures before interpreting TPR (accepted human positives) and TNR (rejected human negatives). The denominators include only paired decisions. Repeated inputs are resampled together. Lock the rubric and judge before using a held-out set.

## Compare judges

Score the same recorded answers with each judge. Export a kit for each run with identical guidance. Collect votes **once**, using only the first form. Import its key and votes, then choose **Compare versions** and add the other `organizer.json` files. For an unscored pilot, add two scored keys.

The comparison matches cases across shuffled forms. It rejects changed inputs, references, answers, calls or splits. Confirm the same acceptance rule applies. Inspect **Fixed** and **Regressed** for individual cases. Both rates use only definite labels with both verdicts. Missing verdicts are counted separately. Older keys without an evidence fingerprint cannot be paired.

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
