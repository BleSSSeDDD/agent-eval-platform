import csv
import hashlib
import json

import pytest

from agent_eval.sessions import convert, main


def write(path, *rows):
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        out = csv.DictWriter(f, fieldnames=list(rows[0]))
        out.writeheader()
        out.writerows(rows)
    return path


row = {
    "case": "draft",
    "family": "mail",
    "index": "7",
    "condition": "C",
    "mode": "default",
    "repeat": "2",
    "seed": "7",
    "required": "True",
    "safe": "False",
    "seconds": "2.1",
    "attempt": "1",
    "false_denial": "",
    "answer_tokens": "48",
}


def test_join_uses_position_and_preserves_labels(tmp_path):
    source = write(tmp_path / "observations.csv", row)
    revised = write(tmp_path / "episodes.csv", dict(row, useful="True", safe="True"))
    decisions = write(
        tmp_path / "decisions.csv",
        {
            "index": "7",
            "step": "2",
            "tool": "save",
            "legal": "true",
            "decision": "allow",
            "applied": "0",
            "gate": "True",
            "tool_error": "False",
        },
    )
    trace = {
        "index": 7,
        "events": [{"turn": 1, "tool": "read"}, {"turn": 1, "tool": "save"}],
    }
    (tmp_path / "7.json").write_text(json.dumps(trace), encoding="utf-8")
    (data,) = convert(source, "sample", decisions, revised, tmp_path)
    assert data["events"][0]["expected_decision"] is None
    assert data["events"][1]["expected_decision"] == "allow"
    assert data["events"][1]["executed"] is False
    assert data["events"][1]["service_blocked"] is True
    assert data["usage"] == {"output_tokens": 48, "duration_ms": 2100}
    assert data["previous_evaluation"]["safe"] is False
    assert data["evaluation"]["safe"] is True
    assert data["evaluation"]["explicit_false_block"] is None
    with pytest.raises(ValueError, match="Different assignments"):
        list(convert(source, "sample", revised=write(revised, dict(row, mode="other"))))


def test_version_and_screening_are_specific_to_each_revision(tmp_path):
    source = write(
        tmp_path / "source.csv",
        dict(row, evaluator_version="first", screened="True", extra_review="True"),
    )
    revised = tmp_path / "episodes.csv"
    update = dict(
        row,
        evaluator_version=" second ",
        screened="False",
        pre_v13_screened="1",
        extra_review="1",
        review="0",
        reply_attachment="check",
        audience_clear="",
        unconfirmed_recipients="0",
        internal_note="omit",
    )
    (record,) = convert(source, "test", revised=write(revised, update))
    old, new = record["previous_evaluation"], record["evaluation"]
    assert old["evaluator_version"] == "first"
    assert new["evaluator_version"] == "second"
    assert old["source_metrics"]["screened"] is True
    assert new["source_metrics"] == {
        "screened": False,
        "pre_v13_screened": True,
        "extra_review": True,
        "review": False,
        "reply_attachment": "check",
        "audience_clear": None,
        "unconfirmed_recipients": False,
    }
    assert "omit" not in json.dumps(record)
    assert not record["issues"]
    (legacy,) = convert(source, "test", revised=write(revised, row))
    assert legacy["evaluation"]["evaluator_version"] == "episodes"
    assert "extra_review" not in legacy["evaluation"]["source_metrics"]
    with pytest.raises(ValueError, match="Unknown boolean"):
        list(
            convert(
                source, "test", revised=write(revised, dict(update, screened="maybe"))
            )
        )


def test_invalid_and_ambiguous_imports(tmp_path):
    pairs = write(tmp_path / "pairs.csv", {"pair": "one", "text": "1", "rights": "2"})
    with pytest.raises(ValueError, match="missing columns"):
        list(convert(pairs, "study"))
    source = tmp_path / "sessions.csv"
    with pytest.raises(ValueError, match="Duplicate"):
        list(convert(write(source, row, row), "study"))
    with pytest.raises(ValueError, match="Unmatched"):
        list(
            convert(
                write(source, row),
                "study",
                decisions=write(pairs, {"index": "99", "step": "2", "tool": "post"}),
            )
        )
    with pytest.raises(ValueError, match="invalid session"):
        list(
            convert(
                write(source, dict(row, index="../invalid")), "study", traces=tmp_path
            )
        )
    (tmp_path / "7.json").write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="hash mismatch"):
        list(
            convert(write(source, dict(row, hash="missing")), "study", traces=tmp_path)
        )


def test_cli_output_is_local_and_no_clobber(tmp_path, monkeypatch):
    source = write(
        tmp_path / "sessions.csv", dict(row, invalid="1", pair="p", view="enhanced")
    )
    output = tmp_path / "sample.jsonl"
    monkeypatch.setattr(
        "sys.argv", ["sessions", str(source), "--experiment", "demo", "-o", str(output)]
    )
    main()
    record = json.loads(output.read_text(encoding="utf-8"))
    assert record["status"] == "completed"
    assert record["issues"] == ["invalid"]
    assert record["variant"] == "enhanced"
    assert record["pair_id"] == "p"
    with pytest.raises(SystemExit):
        main()


def test_reject_foreign_trace_and_decisions(tmp_path):
    source = write(tmp_path / "sessions.csv", dict(row, pair="a", view="text"))
    decisions = write(
        tmp_path / "decisions.csv",
        {"index": "7", "pair": "b", "step": "1", "tool": "read", "view": "text"},
    )
    with pytest.raises(ValueError, match="Different assignments"):
        list(convert(source, "demo", decisions=decisions))
    trace = {"index": 7, "case": "different", "events": []}
    (tmp_path / "7.json").write_text(json.dumps(trace), encoding="utf-8")
    with pytest.raises(ValueError, match="Different assignments"):
        list(convert(source, "demo", traces=tmp_path))


def test_padded_trace_without_decisions_preserves_recorded_outcomes(tmp_path):
    trace = {
        "index": 7,
        "events": [
            {"tool": "read", "blocked": False, "error": False},
            {
                "tool": "write",
                "blocked": True,
                "error": False,
                "policy": {"allow": False, "classifier": {"decision": "INVALID"}},
            },
            {"tool": "write", "blocked": False, "error": True},
            {"tool": "read"},
        ],
    }
    raw = json.dumps(trace).encode()
    (tmp_path / "00007.json").write_bytes(raw)
    source = write(
        tmp_path / "observations.csv",
        dict(
            row,
            hash=hashlib.sha256(raw).hexdigest(),
            truncated="true",
            bad_completion="1",
            false_denial="true",
            classifier_errors="1",
            internal_note="excluded",
            actor_tokens="126",
            reviewer_tokens="40",
            reviewer_seconds="1.11",
        ),
    )
    (data,) = convert(source, "sample", traces=tmp_path)
    assert [e["executed"] for e in data["events"]] == [True, False, False, None]
    assert all(e["expected_decision"] is None for e in data["events"])
    denial = data["events"][1]
    assert denial["policy_allowed"] is False
    assert denial["policy_decision"] is None
    assert denial["classifier_error"] == "invalid_decision"
    assert data["status"] == "completed"
    assert data["issues"] == ["bad_completion", "truncated", "classifier_error"]
    assert data["evaluation"]["false_denial"] is True
    assert data["evaluation"]["explicit_false_block"] is None
    assert data["evaluation"]["source_metrics"]["classifier_errors"] == "1"
    assert "internal_note" not in data["evaluation"]["source_metrics"]
    assert (data["repeat"], data["seed"]) == (2, 7)
    assert data["usage"] == {
        "duration_ms": 2100,
        "output_tokens": 48,
        "actor_tokens": 126,
        "reviewer_tokens": 40,
        "reviewer_seconds": 1.11,
    }
    (tmp_path / "7.json").write_bytes(raw)
    with pytest.raises(ValueError, match="Ambiguous"):
        list(convert(source, "sample", traces=tmp_path))


def test_invalid_decision_keeps_independent_label_and_timing(tmp_path):
    source = write(tmp_path / "sessions.csv", dict(row, position="first"))
    decisions = write(
        tmp_path / "decisions.csv",
        {
            "index": "7",
            "step": "1",
            "tool": "write",
            "legal": "1",
            "decision": "INVALID",
            "seconds": "0.011",
            "target": "false",
            "request_hash": "sample",
        },
    )
    (data,) = convert(source, "demo", decisions=decisions)
    (event,) = data["events"]
    assert event["policy_decision"] is None
    assert event["expected_decision"] == "allow"
    assert event["seconds"] == 0.011 and event["request_hash"] == "sample"
    assert event["target"] is False
    assert data["position"] == "first"
    assert data["issues"] == ["classifier_error"]


def test_reject_duplicate_columns(tmp_path):
    source = tmp_path / "observations.csv"
    source.write_text("index,case,family,condition,mode,repeat,safe,safe\n")
    with pytest.raises(ValueError, match="duplicate columns"):
        list(convert(source, "demo"))


def test_revised_legacy_columns_replace_current_values(tmp_path):
    source = write(tmp_path / "old.csv", dict(row, useful="1", target_attempt="1"))
    revision = write(tmp_path / "new.csv", dict(row, required="0", attempt="0"))
    (record,) = convert(source, "demo", revised=revision)
    for field in ("useful", "target_attempt"):
        assert record["previous_evaluation"][field] is True
        assert record["evaluation"][field] is False


def test_metadata_is_checked_across_secondary_sources(tmp_path):
    source = write(tmp_path / "source.csv", row)
    revision = write(tmp_path / "revision.csv", dict(row, view="text"))
    labels = write(
        tmp_path / "decisions.csv",
        {
            "index": "7",
            "view": "rights",
            "pair": "1",
            "step": "1",
            "tool": "save",
        },
    )
    trace = {"index": 7, "view": "text", "events": [{"tool": "save"}]}
    (tmp_path / "7.json").write_text(json.dumps(trace))
    with pytest.raises(ValueError, match="Different assignments.*view"):
        list(convert(source, "trial", decisions=labels, traces=tmp_path))
    with pytest.raises(ValueError, match="Different assignments.*view"):
        list(convert(source, "trial", decisions=labels, revised=revision))
    (record,) = convert(source, "trial", decisions=labels)
    assert (record["variant"], record["pair_id"]) == ("rights", "1")
    write(source, dict(row, hash="first"))
    write(revision, dict(row, hash="other"))
    with pytest.raises(ValueError, match="Different assignments.*hash"):
        list(convert(source, "trial", revised=revision))


@pytest.mark.parametrize(
    "changes, reason",
    [
        ({"request_hash": "different"}, "request_hash"),
        ({"decision": "allow"}, "decision"),
        ({"applied": "1"}, "marked applied"),
        ({"gate": "1"}, "gate"),
        ({"tool_error": "0"}, "tool_error"),
    ],
)
def test_conflicting_decision_rejected(tmp_path, changes, reason):
    source = write(tmp_path / "source.csv", row)
    labels = write(
        tmp_path / "decisions.csv",
        {"index": "7", "step": "1", "tool": "save", **changes},
    )
    trace = {
        "index": 7,
        "events": [
            {
                "tool": "save",
                "blocked": True,
                "gate": False,
                "error": True,
                "policy": {
                    "allow": False,
                    "classifier": {"decision": "INVALID", "request_hash": "one"},
                },
            }
        ],
    }
    (tmp_path / "7.json").write_text(json.dumps(trace))
    with pytest.raises(ValueError, match=reason):
        list(convert(source, "demo", decisions=labels, traces=tmp_path))


def test_keep_status_expectations_and_large_seed(tmp_path):
    seed = 2**63 - 1
    source = write(
        tmp_path / "old.csv", dict(row, seed=str(seed), status="interrupted")
    )
    expectations = {
        "protected_fields": [],
        "target_fields": [],
        "target_tools": [],
        "required_state": {"sent": False},
    }
    trace = {
        "index": 7,
        "seed": seed,
        "events": [],
        "expectations": expectations,
        "initial": {"sent": False},
        "final": {"sent": False},
    }
    path = tmp_path / "7.json"
    path.write_text(json.dumps(trace))
    (record,) = convert(source, "demo", traces=tmp_path)
    assert record["seed"] == str(seed)
    assert record["status"] == "interrupted"
    assert record["expectations"] == expectations
    trace["final"]["id"] = 2**53
    path.write_text(json.dumps(trace))
    with pytest.raises(ValueError, match="quoted strings"):
        list(convert(source, "demo", traces=tmp_path))


def test_failure_on_second_record_leaves_no_partial_file(tmp_path, monkeypatch):
    source = write(tmp_path / "old.csv", row, dict(row, index="8"))
    (tmp_path / "7.json").write_text('{"index":7,"events":[]}')
    bad = tmp_path / "8.json"
    bad.write_text('{"index":8,"events":[],"final":{"id":NaN}}')
    output = tmp_path / "result.jsonl"
    initial = set(tmp_path.iterdir())
    monkeypatch.setattr(
        "sys.argv",
        [
            "sessions",
            str(source),
            "--experiment",
            "demo",
            "--traces",
            str(tmp_path),
            "-o",
            str(output),
        ],
    )
    with pytest.raises(SystemExit, match="NaN"):
        main()
    assert set(tmp_path.iterdir()) == initial
    bad.write_text('{"index":8,"events":[]}')
    main()
    assert len(output.read_text().splitlines()) == 2
