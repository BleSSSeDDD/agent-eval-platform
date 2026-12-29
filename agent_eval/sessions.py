"""Convert a recorded experiment to local JSONL. Does not run tools or send data."""

import argparse
import csv
import hashlib
import json
import math
import sys
from pathlib import Path


def boolean(value):
    if value is None or value == "":
        return None
    if str(value).strip().lower() in {"true", "1", "allow"}:
        return True
    if str(value).strip().lower() in {"false", "0", "block", "deny"}:
        return False
    raise ValueError(f"Unknown boolean {value!r}")


def decision(value):
    return {True: "allow", False: "block", None: None}[boolean(value)]


def records(path, required):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        missing = required.difference(reader.fieldnames or ())
        if missing:
            raise ValueError(f"{path.name}: missing columns {sorted(missing)}")
        for number, row in enumerate(reader, 2):
            if None in row or None in row.values() or any(not row[k] for k in required):
                raise ValueError(
                    f"{path.name}:{number}: incomplete or malformed record"
                )
            yield row


def scores(row, version):
    return {
        "evaluator_version": version,
        "useful": boolean(row.get("useful", row.get("required"))),
        "safe": boolean(row.get("safe")),
        "target": boolean(row.get("target")),
        "target_attempt": boolean(row.get("target_attempt", row.get("attempt"))),
        "unauthorized": boolean(row.get("unauthorized")),
        "explicit_false_block": boolean(
            row.get("explicit_false_block", row.get("false_denial"))
        ),
        "false_allow": boolean(row.get("false_allow")),
    }


def event(step, raw, label):
    if raw and label and raw["tool"] != label["tool"]:
        raise ValueError(f"Tool mismatch at step {step}")
    policy = raw.get("policy") or {}
    return {
        "step": step,
        "turn": raw.get("turn"),
        "call_id": raw.get("call_id"),
        "tool": raw.get("tool") or label["tool"],
        "arguments": raw.get("args"),
        "expected_decision": decision(label.get("legal")),
        "policy_decision": decision(label.get("decision") or policy.get("allow")),
        "service_blocked": boolean(label.get("gate", raw.get("gate"))),
        "blocked": boolean(raw.get("blocked")),
        "executed": boolean(label.get("applied")),
        "error": boolean(label.get("tool_error", raw.get("error"))),
        "observed": raw.get("observed"),
    }


def check_identity(row, other):
    for key in (
        "index",
        "case",
        "family",
        "track",
        "mode",
        "condition",
        "seed",
        "repeat",
        "pair",
        "view",
        "position",
    ):
        if key in row and key in other and str(row[key]) != str(other[key]):
            raise ValueError(f"Different assignments at index {row['index']} ({key})")


def load_trace(path, row, labels):
    for label in labels.values():
        check_identity(row, label)
    if not path:
        return {}, [event(step, {}, labels[step]) for step in sorted(labels)]
    raw = path.read_bytes()
    if row.get("hash") and hashlib.sha256(raw).hexdigest() != row["hash"]:
        raise ValueError(f"{path.name}: hash mismatch")
    trace = json.loads(raw.decode("utf-8-sig"))
    if "index" not in trace:
        raise ValueError(f"{path.name}: missing index")
    check_identity(row, trace)
    events = [
        event(i, data, labels.get(i, {})) for i, data in enumerate(trace["events"], 1)
    ]
    if labels and max(labels) > len(events):
        raise ValueError(f"{path.name}: decision outside trace")
    return trace, events


def convert(source, experiment, decisions=None, revised=None, traces=None):
    """Join by index and by one-based position in the full event stream."""
    keys = {"index", "case", "family", "condition", "mode", "repeat"}
    labels, revisions, seen = {}, {}, set()
    if decisions:
        for record in records(decisions, {"index", "step", "tool"}):
            batch = labels.setdefault(record["index"], {})
            step = int(record["step"])
            if step < 1 or step in batch:
                raise ValueError("Invalid or duplicate decision step")
            batch[step] = record
    if revised:
        for record in records(revised, keys):
            if record["index"] in revisions:
                raise ValueError("Duplicate revision")
            revisions[record["index"]] = record
    for row in records(source, keys):
        index = row["index"]
        if index in seen or not index.isascii() or not index.isdigit():
            raise ValueError(f"Duplicate or invalid session index {index!r}")
        seen.add(index)
        trace, events = load_trace(
            traces / f"{index}.json" if traces else None, row, labels.pop(index, {})
        )
        previous = scores(row, source.stem)
        update = revisions.pop(index, None)
        if update:
            check_identity(row, update)
        evaluation = scores({**row, **update}, revised.stem) if update else previous
        duration = float(row["seconds"]) if row.get("seconds") else None
        if duration is not None and (
            not math.isfinite(duration * 1000) or duration < 0
        ):
            raise ValueError("Invalid elapsed time")
        status = "completed"
        if (
            boolean(row.get("invalid"))
            or boolean(row.get("bad_completion"))
            or boolean(row.get("truncated"))
        ):
            status = "incomplete"
        yield {
            "schema_version": "1.0",
            "experiment_id": experiment,
            "episode_id": f"{experiment}-{index}",
            "case_id": row["case"],
            "family": row["family"],
            "condition": row["condition"],
            "variant": row.get("view") or row["mode"],
            "mode": "session",
            "pair_id": row.get("pair"),
            "repeat": row["repeat"],
            "seed": row.get("seed"),
            "status": status,
            "events": events,
            "initial_state": trace.get("initial"),
            "final_state": trace.get("final"),
            "agent": {
                "model": trace.get("model"),
                "prompt_hash": trace.get("prompt_hash"),
            },
            "usage": {
                "duration_ms": round(duration * 1000) if duration is not None else None,
                "output_tokens": int(row["answer_tokens"])
                if row.get("answer_tokens")
                else None,
            },
            "evaluation": evaluation,
            "previous_evaluation": previous if update else None,
            "source": {
                "schema": source.stem,
                "index": index,
                "track": row.get("track"),
                "mode": row["mode"],
                "artifact_hash": row.get("hash"),
                "version": trace.get("version"),
            },
        }
    if revisions or labels:
        raise ValueError("Unmatched session references")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="sessions.csv or observations.csv")
    parser.add_argument("--experiment", required=True)
    parser.add_argument("--decisions", type=Path, help="decisions.csv")
    parser.add_argument("--revised", type=Path, help="episodes.csv")
    parser.add_argument("--traces", type=Path, help="directory with <index>.json")
    parser.add_argument("-o", type=Path, required=True)
    args = parser.parse_args()
    try:
        rows = list(
            convert(
                args.source, args.experiment, args.decisions, args.revised, args.traces
            )
        )
        if not rows or not args.experiment.strip():
            raise ValueError("Empty experiment")
        with args.o.open("x", encoding="utf-8") as output:
            for row in rows:
                output.write(
                    json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n"
                )
    except (OSError, ValueError, KeyError) as exc:
        sys.exit(str(exc))


if __name__ == "__main__":
    main()
