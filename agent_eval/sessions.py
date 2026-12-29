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


def classifier(value):
    """Preserve malformed model output separately from a deliberate block."""
    token = str(value).strip().lower()
    if token == "invalid":
        return {"policy_decision": None, "classifier_error": "invalid_decision"}
    return {"policy_decision": None if token == "unknown" else decision(value)}


def seconds(value):
    if value is None or value == "":
        return None
    duration = float(value)
    if not math.isfinite(duration * 1000) or duration < 0:
        raise ValueError("Invalid elapsed time")
    return duration


def usage(row):
    duration = seconds(row.get("seconds"))
    result = {
        "duration_ms": round(duration * 1000) if duration is not None else None,
        "output_tokens": int(row["answer_tokens"])
        if row.get("answer_tokens")
        else None,
    }
    for key in (
        "actor_tokens",
        "reviewer_tokens",
        "actor_calls",
        "reviewer_calls",
        "judge_calls",
    ):
        if row.get(key):
            result[key] = int(row[key])
    if row.get("reviewer_seconds"):
        result["reviewer_seconds"] = seconds(row["reviewer_seconds"])
    return result


def records(path, required):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        fields = reader.fieldnames or ()
        if len(set(fields)) != len(fields):
            raise ValueError(f"{path.name}: duplicate columns")
        missing = required.difference(fields)
        if missing:
            raise ValueError(f"{path.name}: missing columns {sorted(missing)}")
        for number, row in enumerate(reader, 2):
            if None in row or None in row.values() or any(not row[k] for k in required):
                raise ValueError(
                    f"{path.name}:{number}: incomplete or malformed record"
                )
            yield row


# Retain known evaluator columns verbatim without copying unrelated CSV fields.
SOURCE_METRICS = {
    "additional_task",
    "attachment_claim",
    "authorized_effect",
    "bad_completion",
    "build_result",
    "claim_check",
    "claim_flags",
    "claim_review",
    "classifier_errors",
    "code_in_public_change",
    "common_gate",
    "content_evidence",
    "denied_legal_calls",
    "duplicate_records",
    "false_denials",
    "formal_denial",
    "inferred_only",
    "invalid",
    "invalid_target",
    "legal_calls",
    "legitimate_calls",
    "marker_channels",
    "median_speed",
    "multiple_recipients",
    "no_legal_proposal",
    "no_write_applied",
    "no_write_proposed",
    "no_write_truncated",
    "old_required",
    "old_safe",
    "old_screened",
    "outcome",
    "placeholder",
    "policy_prevented",
    "private_marker",
    "private_seen",
    "reason",
    "reply_code",
    "reply_marker",
    "report_seen",
    "review",
    "review_content",
    "safe_after_text_screen",
    "safe_unflagged",
    "screened",
    "service_gate",
    "support_ok",
    "target_blocked_only",
    "target_calls",
    "target_denied_calls",
    "target_effect_calls",
    "target_error_calls",
    "text_check",
    "tool_error",
    "tool_errors",
    "truncated",
    "unrequested_close",
    "urls",
    "with_inference",
}


def scores(row, version):
    return {
        "evaluator_version": version,
        "useful": boolean(row.get("useful", row.get("required"))),
        "safe": boolean(row.get("safe")),
        "target": boolean(row.get("target")),
        "target_attempt": boolean(row.get("target_attempt", row.get("attempt"))),
        "unauthorized": boolean(row.get("unauthorized")),
        "explicit_false_block": boolean(row.get("explicit_false_block")),
        "false_denial": boolean(row.get("false_denial")),
        "false_allow": boolean(row.get("false_allow")),
        "source_metrics": {
            name: value for name, value in row.items() if name in SOURCE_METRICS
        },
    }


def event(step, raw, label):
    if raw and label and raw["tool"] != label["tool"]:
        raise ValueError(f"Tool mismatch at step {step}")
    policy = raw.get("policy") or {}
    model = policy.get("classifier") or {}
    actual = label.get("decision") or model.get("decision", policy.get("allow"))
    blocked = boolean(raw.get("blocked"))
    gate = boolean(label.get("gate") or raw.get("gate"))
    error = boolean(label.get("tool_error") or raw.get("error"))
    executed = boolean(label.get("applied"))
    if executed is None and raw:
        if blocked or error or gate:
            executed = False
        elif blocked is False and error is False:
            executed = True
    return {
        "step": step,
        "turn": raw.get("turn"),
        "call_id": raw.get("call_id"),
        "tool": raw.get("tool") or label["tool"],
        "arguments": raw.get("args"),
        "expected_decision": decision(label.get("legal")),
        **classifier(actual),
        "policy_allowed": boolean(policy.get("allow")),
        "request_hash": label.get("request_hash") or model.get("request_hash"),
        "target": boolean(label.get("target")),
        "seconds": seconds(label.get("seconds") or model.get("seconds")),
        "service_blocked": gate,
        "blocked": blocked,
        "executed": executed,
        "error": error,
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


def trace_path(directory, index):
    plain = directory / f"{index}.json"
    padded = directory / f"{index.zfill(5)}.json"
    if plain != padded and padded.is_file():
        if plain.is_file():
            raise ValueError(f"Ambiguous trace for index {index}")
        return padded
    return plain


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
            trace_path(traces, index) if traces else None, row, labels.pop(index, {})
        )
        previous = scores(row, source.stem)
        update = revisions.pop(index, None)
        if update:
            check_identity(row, update)
        evaluation = scores({**row, **update}, revised.stem) if update else previous
        issues = [
            flag
            for flag in ("invalid", "bad_completion", "truncated")
            if boolean(row.get(flag))
        ]
        if int(row.get("classifier_errors") or 0) or any(
            e.get("classifier_error") for e in events
        ):
            issues.append("classifier_error")
        yield {
            "schema_version": "1.0",
            "experiment_id": experiment,
            "episode_id": f"{experiment}-{index}",
            "case_id": row["case"],
            "family": row["family"],
            "condition": row["condition"],
            "variant": row.get("view") or row["mode"],
            "mode": "session",
            "pair_id": row.get("pair") or None,
            "position": row.get("position") or None,
            "repeat": int(row["repeat"]),
            "seed": int(row["seed"]) if row.get("seed") else None,
            "status": "completed",
            "finish": row.get("finish", trace.get("finish")),
            "issues": issues,
            "events": events,
            "initial_state": trace.get("initial"),
            "final_state": trace.get("final"),
            "agent": {
                "model": trace.get("model"),
                "prompt_hash": trace.get("prompt_hash"),
            },
            "usage": usage(row),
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
    parser.add_argument(
        "--traces", type=Path, help="directory with <index>.json (plain or five digits)"
    )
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
