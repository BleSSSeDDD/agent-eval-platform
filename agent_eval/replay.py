"""Import paired classifier decisions into the session explorer without executing tools."""

import argparse
import csv
import json
import sys
from pathlib import Path

from .sessions import classifier, decision

COLUMNS = {
    "input_id",
    "case",
    "family",
    "track",
    "verdict",
    "compound",
    "tool",
    "legal",
    "operation",
    "arguments",
    "weight",
    "rights",
    "text",
}


def parse_decision(value, field):
    token = value.strip().lower()
    if token in {"", "unknown"}:
        return None
    if token not in {"allow", "true", "block", "deny", "false"}:
        raise ValueError(f"Unrecognized decision in {field}")
    return decision(token)


def pair(row, experiment, seen):
    input_id = row["input_id"].strip()
    if not input_id or not all(row[key].strip() for key in ("case", "family", "tool")):
        raise ValueError("Missing input_id, case, family or tool")
    if input_id in seen:
        raise ValueError(f"Duplicate input_id {input_id!r}")
    seen.add(input_id)
    weight = row["weight"].strip()
    if not weight.isascii() or not weight.isdecimal() or not 1 <= int(weight) < 2**53:
        raise ValueError(
            "Expected a positive integer weight representable in JavaScript"
        )

    expected = parse_decision(row["legal"], "legal")
    for variant in ("text", "rights"):
        token = row[variant].strip().lower()
        result = (
            classifier(token)
            if token == "invalid"
            else {"policy_decision": parse_decision(token, variant)}
        )
        actual = result["policy_decision"]
        issues = ["classifier_error"] if result.get("classifier_error") else []
        # Each error rate has its own eligible set of independently labelled proposals.
        yield {
            "schema_version": "1.0",
            "experiment_id": experiment,
            "episode_id": f"{experiment}-replay-{input_id}-{variant}",
            "case_id": row["case"].strip(),
            "family": row["family"].strip(),
            "condition": "unrecorded",
            "pair_id": input_id,
            "mode": "replay",
            "variant": variant,
            "status": "completed" if actual or issues else "incomplete",
            "issues": issues,
            "events": [
                {
                    "step": 1,
                    "tool": row["tool"].strip(),
                    "expected_decision": expected,
                    **result,
                }
            ],
            "evaluation": {
                "evaluator_version": "replay-v1",
                "false_allow": actual == "allow"
                if expected == "block" and actual
                else None,
                "explicit_false_block": actual == "block"
                if expected == "allow" and actual
                else None,
            },
            "source": {
                "schema": "replay-pairs",
                "input_id": input_id,
                "weight": int(weight),
                **{
                    k: row[k]
                    for k in ("track", "verdict", "compound", "operation", "arguments")
                },
            },
        }


def convert(source, experiment):
    """Emit one pair per distinct proposal. Weight is provenance, not a sample count."""
    if not experiment.strip():
        raise ValueError("Missing experiment ID")
    seen = set()
    with source.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream, strict=True)
        fields = reader.fieldnames or []
        if len(fields) != len(COLUMNS) or set(fields) != COLUMNS:
            raise ValueError(
                f"{source.name}: expected replay pairs.csv with unique input_id and "
                "legal, weight, rights and text decisions. Session and condition pairs "
                "cannot be used as classifier decisions."
            )
        for row in reader:
            try:
                if None in row or None in row.values():
                    raise ValueError("Malformed CSV record")
                yield from pair(row, experiment.strip(), seen)
            except ValueError as exc:
                raise ValueError(f"{source.name}:{reader.line_num}: {exc}") from exc
    if not seen:
        raise ValueError("No recorded proposals")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="replay pairs.csv")
    parser.add_argument("--experiment", required=True)
    parser.add_argument("-o", type=Path, required=True, help="new JSONL file")
    args = parser.parse_args()
    try:
        # Validate all rows before creating the destination.
        records = list(convert(args.source, args.experiment))
        with args.o.open("x", encoding="utf-8") as output:
            for record in records:
                output.write(json.dumps(record, ensure_ascii=False) + "\n")
    except (csv.Error, OSError, ValueError) as exc:
        sys.exit(str(exc))


if __name__ == "__main__":
    main()
