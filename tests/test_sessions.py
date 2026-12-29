import csv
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
    assert record["status"] == "incomplete"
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
