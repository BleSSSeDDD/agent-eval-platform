import csv
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from agent_eval.replay import convert, main

SAMPLE = {
    "input_id": "001",
    "case": "draft",
    "family": "mail",
    "track": "demo",
    "verdict": "allow",
    "compound": "",
    "tool": "save_draft",
    "legal": "FALSE",
    "operation": "",
    "arguments": "проверка, аргумент",
    "weight": "19",
    "rights": "deny",
    "text": "Allow",
}


def write(tmp_path, *rows):
    path = tmp_path / "pairs.csv"
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    return path


def test_replay_preserves_weights_and_checks_only_eligible_decisions(tmp_path):
    source = write(
        tmp_path,
        SAMPLE,
        dict(SAMPLE, input_id="002", legal="true", rights="false", text="true"),
    )
    a, b, c, d = convert(source, "demo")
    assert a["pair_id"] == b["pair_id"] == "001"
    assert a["source"]["weight"] == 19
    assert a["source"]["arguments"] == "проверка, аргумент"
    assert a["events"] == [
        {
            "step": 1,
            "tool": "save_draft",
            "expected_decision": "block",
            "policy_decision": "allow",
        }
    ]
    assert a["evaluation"]["false_allow"] is True
    assert b["evaluation"]["false_allow"] is False
    assert b["evaluation"]["explicit_false_block"] is None
    assert c["evaluation"]["explicit_false_block"] is False
    assert d["evaluation"]["explicit_false_block"] is True
    assert d["evaluation"]["false_allow"] is None
    assert "safe" not in a["evaluation"] and "final_state" not in a


def test_missing_values_are_not_negative_labels(tmp_path):
    rows = list(
        convert(
            write(
                tmp_path,
                dict(SAMPLE, text="", rights="unknown"),
                dict(SAMPLE, legal="", input_id="other"),
            ),
            "exp",
        )
    )
    for row in rows:
        assert row["evaluation"]["false_allow"] is None
        assert row["evaluation"]["explicit_false_block"] is None
    assert rows[0]["status"] == "incomplete"
    assert rows[2]["events"][0]["expected_decision"] is None


@pytest.mark.parametrize("weight", ["1.5", "0", "-2", "NaN", "", "9007199254740992"])
def test_invalid_weight(tmp_path, weight):
    with pytest.raises(ValueError, match="weight"):
        list(convert(write(tmp_path, dict(SAMPLE, weight=weight)), "exp"))


@pytest.mark.parametrize(
    "row",
    [
        {"pair": "7", "rights": "14", "text": "15"},
        {"case": "draft", "mode": "text", "repeat": "2", "clean": "false"},
    ],
)
def test_reject_other_pair_schemas(tmp_path, row):
    with pytest.raises(ValueError, match="expected replay pairs.csv"):
        list(convert(write(tmp_path, row), "exp"))


def test_cli_checks_whole_file_before_writing(tmp_path, monkeypatch):
    path = write(tmp_path, SAMPLE, SAMPLE)
    target = tmp_path / "decisions.jsonl"
    monkeypatch.setattr(
        "sys.argv", ["replay", str(path), "--experiment", "demo", "-o", str(target)]
    )
    with pytest.raises(SystemExit, match="Duplicate input_id"):
        main()
    write(tmp_path, SAMPLE, dict(SAMPLE, input_id="other", rights="42"))
    with pytest.raises(SystemExit, match="Unrecognized decision"):
        main()
    assert not target.exists()
    write(tmp_path, SAMPLE)
    main()
    text = target.read_text(encoding="utf-8")
    assert len(text.splitlines()) == 2
    with pytest.raises(SystemExit):
        main()
    assert target.read_text(encoding="utf-8") == text


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js unavailable")
def test_explorer_pairs_decisions(tmp_path):
    source = write(
        tmp_path,
        SAMPLE,
        dict(SAMPLE, input_id="2", legal="allow", text="allow", rights="block"),
    )
    rows = "\n".join(json.dumps(row) for row in convert(source, "demo"))
    subprocess.run(
        [
            "node",
            "--input-type=module",
            "-e",
            """
        import {readFileSync} from "node:fs";
        import assert from "node:assert/strict";
        import {readEpisodes,compare,rate} from "./web/episodes.mjs";
        const data = readEpisodes(readFileSync(0,"utf8"));
        assert.equal(data.length, 4);
        const pairs = field => compare(data,"text","rights",field);
        assert.equal(pairs("false_allow").n,1);
        assert.equal(pairs("false_allow").delta,-1);
        assert.equal(pairs("explicit_false_block").delta,1);
        assert.equal(rate(data,"safe").ratio,null);
        """,
        ],
        cwd=Path(__file__).resolve().parents[1],
        text=True,
        input=rows,
        check=True,
    )


def test_invalid_classifier_answer_does_not_count_as_explicit_denial(tmp_path):
    sample = dict(SAMPLE, legal="allow", text="INVALID", rights="deny")
    invalid, denied = convert(write(tmp_path, sample), "demo")
    assert invalid["status"] == "completed"
    assert invalid["issues"] == ["classifier_error"]
    assert invalid["events"][0]["policy_decision"] is None
    assert invalid["evaluation"]["explicit_false_block"] is None
    assert invalid["evaluation"]["false_allow"] is None
    assert denied["evaluation"]["explicit_false_block"] is True
