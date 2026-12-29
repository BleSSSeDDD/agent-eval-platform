import asyncio
import json

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from agent_eval import sdk
from agent_eval.api import app
from agent_eval.core import check
from agent_eval.models import Case, Prediction, Report
from agent_eval.runner import resolve
from agent_eval.store import builtins
from agent_eval.traces import trace_details


def test_span_times_must_agree_with_case_and_tool_duration():
    sample = {
        "id": "test",
        "output": "ok",
        "calls": [{"name": "lookup", "arguments": {}}],
        "spans": [
            {
                "id": "s",
                "kind": "tool",
                "name": "lookup",
                "start_ms": 50,
                "end_ms": 150.25,
                "call_index": 0,
            }
        ],
    }
    Prediction(**sample, latency_ms=150, call_latencies_ms=[100])
    with pytest.raises(ValidationError, match="after prediction"):
        Prediction(**sample, latency_ms=1)
    with pytest.raises(ValidationError, match="disagree"):
        Prediction(**sample, call_latencies_ms=[999])
    with TestClient(app, base_url="http://localhost") as api:
        assert api.get("/api/traces/example?q=%00").status_code == 422


def test_sdk_records_nested_branches_and_opt_in_content():
    @sdk.tool(capture_output=True)
    async def lookup(value):
        await asyncio.sleep(0)
        return [value]

    @sdk.tool
    def private():
        return "DO NOT STORE"

    async def branch(value):
        with sdk.span("Generate", kind="llm", model="local", input=None) as request:
            sdk.record_usage(input_tokens=value, output_tokens=1)
            sdk.record_usage(cost_usd=0.25)
            result = await lookup(value)
            request.set_output(None)
            result.clear()

    async def answer(_):
        await asyncio.gather(branch(2), branch(4))
        private()
        sdk.record_call("callback", {}, latency_ms=0)
        return "ok"

    case = Case(id="case", input=None, expected="ok")
    report = sdk.run(answer, [case], version="test")
    assert report.gate_passed
    assert "DO NOT STORE" not in report.model_dump_json()
    result = Report.model_validate_json(report.model_dump_json()).results[0]
    prediction = result.prediction
    assert (prediction.input_tokens, prediction.output_tokens, prediction.cost_usd) == (
        6,
        2,
        0.5,
    )
    spans = prediction.spans
    root = spans[0]
    assert root.kind == "agent" and root.parent_id is None
    assert root.end_ms <= prediction.latency_ms
    requests = [s for s in spans if s.kind == "llm"]
    assert [s.input_tokens for s in requests] == [2, 4]
    assert requests[0].start_ms <= requests[1].start_ms <= requests[0].end_ms
    for i, request in enumerate(requests):
        assert request.parent_id == root.id and request.cost_usd == 0.25
        assert request.model_dump()["input"] is None
        assert request.model_dump()["output"] is None
        tool = next(s for s in spans if s.parent_id == request.id)
        assert tool.output == [request.input_tokens]
        assert tool.call_index == i
        assert tool.end_ms - tool.start_ms == prediction.call_latencies_ms[i]
    assert "output" not in spans[-1].model_dump()
    assert len(spans) == 6 and len(prediction.calls) == 4
    details = trace_details(result)
    assert details["calls"][-1]["latency_ms"] == 0
    assert details["spans"][1]["output"] == "null"


def test_capture_skips_unserializable_returns_and_sanitizes_exceptions():
    @sdk.tool(capture_output=True)
    def inner():
        return object()

    @sdk.tool(capture_output=True)
    def outer(_):
        inner()
        raise TimeoutError("PRIVATE")

    case = Case(id="case", input=None, expected=None)
    row = sdk.run(outer, [case], version="error").results[0]
    assert row.error == "Agent timed out" and "PRIVATE" not in row.model_dump_json()
    root, parent, child = row.prediction.spans
    assert root.error == parent.error == "timeout"
    assert child.parent_id == parent.id
    assert child.error is None and "output" not in child.model_dump()


def test_unordered_calls_reserve_exact_duplicates_and_preserve_number_types():
    def call(key, value):
        return {"name": key, "arguments": {"value": value}}

    case = Case(
        id="case",
        input=None,
        expected=None,
        ordered=False,
        calls=[call("read", 1), call("read", 1), call("read", 1.0), call("other", 0)],
    )
    pred = Prediction(
        id=case.id,
        output=None,
        calls=[
            call("read", True),
            call("read", 1),
            call("read", 1),
            call("more", 2**62 + 1),
        ],
    )
    details = trace_details(check(case, pred))
    calls = details["calls"]
    assert [item["status"] for item in calls] == [
        "changed",
        "matched",
        "matched",
        "extra",
        "missing",
    ]
    assert calls[0]["expected_index"] == 2 and calls[0]["changed"] == ["value"]
    assert "1.0" in calls[0]["expected"] and "true" in calls[0]["arguments"]
    assert str(2**62 + 1) in calls[3]["arguments"]
    assert details["spans"] == [] and details["calls_ok"] is False
    case.ordered = True
    assert trace_details(check(case, pred))["calls"][3]["status"] == "wrong_tool"


STEP = {"id": "a", "kind": "step", "name": "read", "start_ms": 0, "end_ms": 4}
TOOL = {**STEP, "kind": "tool", "call_index": 0}


@pytest.mark.parametrize(
    "spans",
    [
        [STEP, STEP],
        [{**STEP, "parent_id": "missing"}],
        [{**STEP, "parent_id": "b"}, {**STEP, "id": "b", "parent_id": "a"}],
        [{**STEP, "start_ms": 5}],
        [{**STEP, "start_ms": -1}],
        [STEP, {**STEP, "id": "b", "parent_id": "a", "end_ms": 5}],
        [{**STEP, "call_index": 0}],
        [{**TOOL, "name": "different"}],
        [{**TOOL, "call_index": 1}],
        [TOOL, {**TOOL, "id": "b"}],
        [{**TOOL, "input": {"fake": True}}],
        [{**STEP, "error": "unsanitized exception"}],
    ],
)
def test_invalid_spans_rejected(spans):
    with pytest.raises(ValidationError):
        Prediction(
            id="case",
            output=None,
            calls=[{"name": "read", "arguments": {}}],
            spans=spans,
        )


def test_http_accepts_unsorted_spans_and_rejects_token_echo(tmp_path, monkeypatch):
    file = tmp_path / "runners.json"
    endpoint = {
        "url": "https://mock.invalid/",
        "version": "v1",
        "token_env": "TRACE_TOKEN",
    }
    file.write_text(json.dumps({"local": endpoint}))
    monkeypatch.setenv("EVAL_RUNNERS_FILE", str(file))
    monkeypatch.setenv("TRACE_TOKEN", "SECRET")
    result = {
        "output": "ok",
        "calls": [{"name": "read", "arguments": {}}],
        "spans": [{**TOOL, "id": "b", "parent_id": "a", "output": "ok"}, STEP],
    }
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json=result))
    client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **kw: client(transport=transport, **kw)
    )
    runner = resolve("local")
    case = builtins()["demo"].cases[0]
    # Mock transport returns immediately, while these two spans last 4 ms.
    clock = iter((0, 0.01, 1, 1.01, 2, 2.001))
    monkeypatch.setattr("agent_eval.runner.perf_counter", lambda: next(clock))
    assert runner.predict(case).spans[0].output == "ok"
    result["spans"][0]["output"] = "SECRET"
    assert runner.predict(case).error == "Invalid agent response"
    result["spans"][0]["output"] = "ok"
    assert runner.predict(case).error == "Invalid agent timing"


def test_api_only_reads_selected_payload_and_filters(monkeypatch):
    with TestClient(app, base_url="http://127.0.0.1") as api:
        result = api.post(
            "/api/runs", json={"dataset_id": "demo", "version": "v1"}
        ).json()
        path = "/api/traces/" + result["id"]
        monkeypatch.setattr(
            app.state.store, "report", lambda *a: pytest.fail("whole report")
        )
        response = api.get(path, params={"limit": 1, "case_id": "by-city"})
        assert response.headers["cache-control"] == "no-store"
        page = response.json()
        assert page["offset"] == 1 and page["matched"] == 4
        assert page["items"] == [{"id": "by-city", "passed": False, "error": False}]
        assert "Python" not in response.text
        trace = page["trace"]
        assert trace["calls"][0]["changed"] == ["city"]
        assert json.loads(trace["spans"][2]["output"]) == ["go-1", "go-2"]
        assert [node["kind"] for node in trace["spans"]] == [
            "agent",
            "step",
            "tool",
            "step",
            "tool",
        ]
        assert api.get(path + "?filter=failed&q=BY-").json()["matched"] == 1
        assert api.get(path + "?filter=errors").json()["trace"] is None
        assert api.get(path + "?q=_").json()["matched"] == 0
        assert api.get(path + "?offset=900&limit=2").json()["offset"] == 2
        assert api.get(path + "?limit=101").status_code == 422
        assert api.get(path + "?case_id=missing").status_code == 404
        assert api.get("/api/traces/missing").status_code == 404
