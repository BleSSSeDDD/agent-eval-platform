import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from agent_eval.__main__ import main
from agent_eval.core import calibrate, check, compare, evaluate
from agent_eval.models import Calibration, Case, Dataset, Prediction, RunInput
from agent_eval.store import ROOT, Store, builtins


def test_demo_diff_and_gate(tmp_path, capsys):
    before, after = (str(tmp_path / name) for name in ("v1.json", "v2.json"))
    assert main(["run", "--version", "v1", "--report", before]) == 1
    assert main(["run", "--baseline", before, "--report", after, "--save"]) == 0
    report = json.loads(Path(after).read_text(encoding="utf-8"))
    assert report["improvements"] == ["by-city", "no-match"]
    assert Store().report(report["id"]).gate_passed
    assert main(["run", "--version", "v1", "--min-pass", "0", "--baseline", after]) == 1
    assert "**Regressions** by-city, no-match" in capsys.readouterr().out
    assert main(["run", "--dataset", before]) == 2


def test_calls_order_arguments_and_multiplicity():
    a = {"name": "lookup", "arguments": {"id": 1}}
    b = {"name": "write", "arguments": {"text": "ok"}}
    case = Case(id="one", input={}, expected=1, calls=[a, b])
    reversed_calls = Prediction(id="one", output=1, calls=[b, a])
    assert not check(case, reversed_calls).passed
    case.ordered = False
    assert check(case, reversed_calls).passed
    for calls in ([a], [b, a, b], [a, a], [b, {**a, "arguments": {"id": True}}]):
        assert not check(case, Prediction(id="one", output=1, calls=calls)).calls_ok
    assert not check(case, Prediction(id="one", output=True, calls=[a, b])).output_ok
    assert not check(Case(id="one", input={}, expected=1, calls=[]), reversed_calls).passed


def test_internhub_import():
    path = ROOT / "data" / "internhub.predictions.json"
    assert (
        main(
            ["run", "--dataset", str(ROOT / "data" / "internhub.json"), "--predictions", str(path)]
        )
        == 0
    )
    case = builtins()["internhub"].cases[2]
    items = json.loads(path.read_text(encoding="utf-8"))[2]["output"]
    a, b = items
    a["company_name"] = "  СПЕКТР "
    assert check(case, Prediction(id=case.id, output=items)).passed
    for rows in (
        [a, a],
        [b],
        items + [b],
        [{**a, "min_salary": True}, b],
        [{**a, "tech_stack": ["Go"]}, b],
        None,
    ):
        assert not check(case, Prediction(id=case.id, output=rows)).passed


@pytest.mark.parametrize("ids", [[], ["a", "a"], ["b"], ["a", "b"]])
def test_reject_incomplete_or_duplicate_predictions(ids):
    data = Dataset(id="d", name="d", cases=[Case(id="a", input="", expected=None)])
    payload = RunInput(
        dataset_id="d", version="a", predictions=[Prediction(id=key, output=None) for key in ids]
    )
    with pytest.raises(ValueError, match="exactly one"):
        evaluate(data, payload)


def test_always_passing_judge_misses_every_wrong_answer():
    votes = []
    for i in range(21):
        key = str(i)
        row = check(Case(id=key, input="", expected=True), Prediction(id=key, output=i < 19))
        row.human_ok = row.output_ok
        row.judge_ok = True if i < 20 else None
        votes.append(row)
    scores = calibrate(votes)
    assert scores.precision == 0.95
    assert scores.tpr == 1 and scores.tnr == 0
    assert scores.fp == 1  # No decision on the last answer.
    legacy = scores.model_dump(exclude={"tpr", "tnr"})
    assert Calibration.model_validate(legacy) == scores
    with pytest.raises(ValidationError, match="tnr"):
        Calibration.model_validate({**legacy, "tnr": 1.0})


def test_errors_and_incomplete_metrics():
    data = Dataset(
        id="d", name="d", cases=[Case(id=key, input="", expected=None) for key in ("a", "b")]
    )
    request = RunInput(
        dataset_id="d",
        version="test",
        min_pass=0,
        predictions=[
            {"id": "b", "error": "timeout", "latency_ms": 100},
            {"id": "a", "output": None, "latency_ms": 30, "cost_usd": 0.1},
        ],
    )
    report = evaluate(data, request)
    assert report.errors == 1 and not report.gate_passed
    assert report.avg_latency_ms == 65 and report.p95_latency_ms == 100
    assert report.cost_usd is None
    with pytest.raises(ValidationError):
        Prediction(id="a")
    request.predictions[0] = Prediction(id="b", output=None, cost_usd=0.2)
    assert evaluate(data, request).cost_usd == pytest.approx(0.3)
    data.cases[0] = Case(id="a", input="changed", expected=None)
    with pytest.raises(ValueError, match="identical"):
        compare(evaluate(data, request).results, None, report)
