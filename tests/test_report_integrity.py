import json
from unittest.mock import Mock

import httpx
import pytest
from fastapi.testclient import TestClient

from agent_eval.__main__ import main
from agent_eval.api import app
from agent_eval.core import compare, evaluate
from agent_eval.integrations import Verdict, try_export
from agent_eval.models import Case, Dataset, Report, RunInput
from agent_eval.store import Store


def sample():
    cases = [
        Case(id="direct", input="input", expected={"result": [1]}),
        Case(id="semantic", input="input", expected="yes", match="judge"),
    ]
    dataset = Dataset(id="data", name="custom", cases=cases)
    request = RunInput(
        dataset_id=dataset.id,
        version="trial",
        judge=True,
        predictions=[{"id": c.id, "output": c.expected} for c in cases],
    )
    return (
        dataset,
        request,
        Mock(model="test", return_value=Verdict(passed=True, reason="ok")),
    )


def test_unscored_pairs_are_neither_regressions_nor_improvements():
    data, request, judge = sample()
    before = evaluate(data, request, judge=judge)
    judge.side_effect = httpx.ReadTimeout("offline")
    failed = evaluate(data, request, before, judge)
    assert failed.errors == 2 and failed.passed == failed.scored == 1
    assert not failed.gate_passed
    assert failed.excluded == ["semantic"]
    assert not failed.regressions
    judge.side_effect = None
    recovered = evaluate(data, request, failed, judge)
    assert recovered.gate_passed and recovered.scored == 2
    assert recovered.excluded == ["semantic"]
    assert not recovered.improvements
    request.predictions[0].error = "unavailable"
    errored = evaluate(data, request, before, judge)
    assert errored.excluded == ["direct"]
    assert not errored.gate_passed and not errored.regressions


def test_report_isolated_from_nested_python_mutation():
    data, request, judge = sample()
    report = evaluate(data, request, judge=judge)
    saved = report.model_dump_json()
    data.cases[0].expected["result"].append(2)
    request.predictions[0].output["result"].append(3)
    assert report.model_dump_json() == saved
    with pytest.raises(ValueError, match="identical"):
        evaluate(data, request, report, judge)
    assert judge.call_count == 2


@pytest.mark.parametrize(
    "change", ["model", "verdict", "output", "id", "duplicate", "total", "calibration", "gate"]
)
def test_preflight_validates_external_baseline_before_any_judge_call(change):
    data, request, judge = sample()
    previous = evaluate(data, request, judge=judge)
    judge.reset_mock()
    first = previous.results[0]
    if change == "model":
        previous.judge_model = "other"
    elif change == "verdict":
        first.passed = False
    elif change == "output":
        first.prediction.output = {"result": [False]}
    elif change == "id":
        first.prediction.id = "different"
    elif change == "duplicate":
        previous.results.append(first)
    elif change == "calibration":
        previous.calibration.tp += 1
    elif change == "gate":
        previous.regressions.append("direct")
    else:
        previous.passed += 1
    with pytest.raises(ValueError, match="identical|inconsistent"):
        evaluate(data, request, previous, judge)
    judge.assert_not_called()


def test_mismatched_predictions_list_the_offending_ids():
    data, request, judge = sample()
    request.predictions[0].id = "extra"
    request.predictions.append(request.predictions[1])
    with pytest.raises(
        ValueError,
        match=r"missing \[direct\].*unexpected \[extra\].*duplicate \[semantic\]",
    ):
        evaluate(data, request, judge=judge)
    judge.assert_not_called()


def test_cli_saves_baseline_and_handles_repeated_import(tmp_path):
    base = tmp_path / "v1.json"
    assert main(["run", "--version", "v1", "--report", str(base)]) == 1
    for _ in range(2):
        assert main(["run", "--baseline", str(base), "--save"]) == 0
    store = Store()
    assert len(store.runs()) == 3
    current = store.report(store.runs()[0].id)
    earlier = store.report(current.baseline_id)
    assert json.loads(base.read_bytes())["id"] == earlier.id
    assert compare(current.results, None, earlier).improvements == current.improvements
    saved = base.read_bytes()
    assert main(["run", "--baseline", str(base), "--report", str(base)]) == 2
    assert base.read_bytes() == saved
    modified = json.loads(saved)
    modified["version"] = "conflicting-version"
    base.write_text(json.dumps(modified), encoding="utf-8")
    assert main(["run", "--baseline", str(base), "--save"]) == 2
    assert store.report(earlier.id).version == earlier.version
    assert len(store.runs()) == 3


def test_cli_keeps_report_on_export_failure_and_allows_retry(tmp_path, monkeypatch, capsys):
    sdk = pytest.importorskip("langfuse")
    monkeypatch.setenv("LANGFUSE_BASE_URL", "http://127.0.0.1:1")
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "public")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "private")
    client = Mock()
    client.start_as_current_observation.side_effect = RuntimeError("private")
    monkeypatch.setattr(sdk, "Langfuse", Mock(return_value=client))
    out = tmp_path / "result.json"
    assert main(["run", "--save", "--report", str(out)]) == 2
    err = capsys.readouterr().err
    assert "Langfuse export failed" in err and "private" not in err
    report = Report.model_validate_json(out.read_bytes())
    store = Store()
    assert store.report(report.id).export_status == report.export_status == "failed"
    assert "private" not in report.export_error and report.gate_passed
    monkeypatch.setattr("agent_eval.integrations.export_traces", Mock())
    retried = try_export(report)
    assert retried.export_status == "sent" and retried.export_error is None
    assert report.export_status == "failed"
    store.update_export(retried)
    assert store.report(report.id).export_status == "sent"


def test_export_preflight_and_retry_do_not_repeat_judge_calls(monkeypatch):
    sdk = pytest.importorskip("langfuse")
    monkeypatch.setenv("LANGFUSE_BASE_URL", "http://127.0.0.1:1")
    monkeypatch.delenv("LANGFUSE_SECRET_KEY", raising=False)
    monkeypatch.setenv("OLLAMA_MODEL", "test")
    judge = Mock(return_value=Verdict(passed=True, reason="ok"))
    monkeypatch.setattr("agent_eval.integrations.Ollama.__call__", judge)
    with TestClient(app, base_url="http://localhost") as api:
        payload = {"dataset_id": "demo", "version": "v2", "judge": True}
        assert api.post("/api/runs", json=payload).status_code == 422
        judge.assert_not_called()
        monkeypatch.setenv("LANGFUSE_SECRET_KEY", "private")
        monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "public")
        client = Mock()
        client.start_as_current_observation.side_effect = RuntimeError("private")
        monkeypatch.setattr(sdk, "Langfuse", Mock(return_value=client))
        report = api.post("/api/runs", json=payload).json()
        assert report["export_status"] == "failed"
        path = f"/api/runs/{report['id']}"
        assert api.get(path).json() == report
        monkeypatch.setattr("agent_eval.integrations.export_traces", Mock())
        assert api.post(path + "/export-traces").json()["export_status"] == "sent"
        assert api.post(path + "/export-traces").status_code == 422
        assert judge.call_count == len(report["results"])
        assert api.get(path).json()["export_status"] == "sent"
