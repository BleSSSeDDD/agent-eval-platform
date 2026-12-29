import asyncio
import json

import httpx
import pytest
from pydantic import ValidationError

from agent_eval import sdk
from agent_eval.__main__ import main
from agent_eval.models import Case, Prediction
from agent_eval.runner import MAX_RESPONSE, resolve, runners
from agent_eval.store import Store, builtins


@pytest.fixture(autouse=True)
def clear_registry(monkeypatch):
    monkeypatch.delenv("EVAL_RUNNERS_FILE", raising=False)


def test_sdk_compares_and_saves_actual_calls():
    @sdk.tool(name="search")
    def lookup(query):
        sdk.record_usage(input_tokens=2, output_tokens=1)
        query.clear()
        return "ok"

    calls = [{"name": "search", "arguments": {"query": ["a"]}}]
    case = Case(id="a", input=["a"], expected="ok", calls=calls)
    baseline = sdk.run(lambda _: None, [case], version="old")
    report = sdk.run(lookup, [case], version="new", baseline=baseline, save=True)
    assert case.input == ["a"] and report.gate_passed
    assert (report.input_tokens, report.output_tokens, report.cost_usd) == (2, 1, None)
    assert report.improvements == ["a"]
    stored = Store().report(report.id)
    assert Store().report(stored.baseline_id).version == "old"
    item = stored.results[0].prediction
    assert item.latency_ms >= item.call_latencies_ms[0] >= 0
    assert lookup([]) == "ok"


def test_invalid_baseline_does_not_invoke_agent():
    cases = [{"id": "test", "input": 1, "expected": 1}]
    baseline = sdk.run(int, cases, version="old")
    cases[0]["expected"] = 2
    called = []
    with pytest.raises(ValueError, match="identical"):
        sdk.run(called.append, cases, version="new", baseline=baseline)
    assert called == []


def test_async_tools_keep_call_order_and_isolate_concurrent_runs():
    @sdk.tool
    async def lookup(value):
        await asyncio.sleep(0)
        return value

    async def agent(value):
        values = await asyncio.gather(lookup(value), lookup(value + 1))
        sdk.record_call("sum", {"values": values})
        return sum(values)

    async def run(value):
        cases = [{"id": "test", "input": value, "expected": 2 * value + 1}]
        return await sdk.arun(agent, cases, version="async")

    async def both():
        return await asyncio.gather(run(2), run(9))

    for report, value in zip(asyncio.run(both()), (2, 9), strict=True):
        assert report.gate_passed
        item = report.results[0].prediction
        assert [c.arguments for c in item.calls] == [
            {"value": value},
            {"value": value + 1},
            {"values": [value, value + 1]},
        ]
        assert item.call_latencies_ms[-1] is None


def test_compiled_langgraph_agent():
    from langgraph.graph import END, START, StateGraph

    @sdk.tool
    def double(value):
        return 2 * value

    graph = StateGraph(dict)
    graph.add_node("double", lambda state: {"n": double(state["n"])})
    graph.add_edge(START, "double")
    graph.add_edge("double", END)
    case = Case(
        id="g",
        input={"n": 2},
        expected={"n": 4},
        calls=[{"name": "double", "arguments": {"value": 2}}],
    )
    assert sdk.run(graph.compile(), [case], version="graph").gate_passed


def test_runtime_errors_preserve_calls_and_allow_next_case():
    @sdk.tool
    def check(value):
        if not value:
            raise RuntimeError("PRIVATE")
        return value

    cases = [Case(id=str(v), input=v, expected=v) for v in (0, 1)]
    report = sdk.run(check, cases, version="err", min_pass=0)
    assert report.passed == 1 and report.errors == 1 and not report.gate_passed
    assert report.results[0].prediction.calls[0].name == "check"
    assert "PRIVATE" not in report.model_dump_json()
    with pytest.raises(ValidationError):
        Prediction(id="bad", output=None, call_latencies_ms=[0])


def test_cli_and_api_runner_separation(tmp_path):
    assert set(runners()) == {"demo-v1", "demo-v2"}
    assert main(["run", "--runner", "demo-v2"]) == 0
    target = "examples.vacancy_agent:answer"
    assert main(["run", "--runner", target]) == 2
    assert main(["run", "--agent", "file.py"]) == 2
    path = tmp_path / "report.json"
    assert main(["run", "--agent", target, "--report", str(path)]) == 0
    assert json.loads(path.read_bytes())["results"][0]["prediction"][
        "call_latencies_ms"
    ]


def configure(tmp_path, monkeypatch, **options):
    path = tmp_path / "registry.json"
    spec = {"url": "https://private.example/predict", "version": "test", **options}
    path.write_text(json.dumps({"configured": spec}), encoding="utf-8")
    monkeypatch.setenv("EVAL_RUNNERS_FILE", str(path))
    return resolve("configured")


@pytest.mark.parametrize(
    "bad",
    [
        {"url": "https://user:PRIVATE@example.org/"},
        {"url": "https://example.org/?key=PRIVATE"},
        {"url": "file:///PRIVATE"},
        {"token": "PRIVATE"},
        {"timeout_s": 0},
        {"module": "PRIVATE"},
    ],
)
def test_reject_unsafe_configuration(tmp_path, monkeypatch, bad):
    with pytest.raises(ValueError, match="EVAL_RUNNERS_FILE") as exc:
        configure(tmp_path, monkeypatch, **bad)
    assert "PRIVATE" not in str(exc.value)


def test_cli_rejects_lossy_output(tmp_path):
    source = tmp_path / "cases.json"
    source.write_text('[{"id":"a","input":0,"expected":1.0}]')
    predictions = tmp_path / "predictions.json"
    predictions.write_text('[{"id":"a","output":1.00000000000000001}]')
    assert (
        main(["run", "--dataset", str(source), "--predictions", str(predictions)]) == 2
    )


def mock_http(monkeypatch, handler):
    constructor = httpx.AsyncClient

    def client(**kwargs):
        return constructor(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", client)


def test_http_sends_only_inputs_without_expected_answers(tmp_path, monkeypatch):
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={"output": "ok", "input_tokens": 2})

    mock_http(monkeypatch, handler)
    runner = configure(tmp_path, monkeypatch, token_env="TEST_AGENT_TOKEN")
    case = builtins()["demo"].cases[0]
    monkeypatch.delenv("TEST_AGENT_TOKEN", raising=False)
    assert runner.predict(case).error and not requests
    monkeypatch.setenv("TEST_AGENT_TOKEN", "PRIVATE")
    item = runner.predict(case)
    assert item.output == "ok" and item.input_tokens == 2 and item.id == case.id
    assert requests[0].headers["Authorization"] == "Bearer PRIVATE"
    assert json.loads(requests[0].content) == {"input": case.input, "id": case.id}
    assert "private.example" not in repr(runner)


@pytest.mark.parametrize(
    "failure", ["redirect", "timeout", "wrong-id", "echo", "large", "precision"]
)
def test_http_errors_are_sanitized(tmp_path, monkeypatch, failure):
    runner = configure(tmp_path, monkeypatch, token_env="TEST_AGENT_TOKEN")
    monkeypatch.setenv("TEST_AGENT_TOKEN", "PRIVATE")
    requests = []

    def handler(request):
        requests.append(request)
        if failure == "timeout":
            raise httpx.ReadTimeout("PRIVATE")
        if failure == "redirect":
            return httpx.Response(302, headers={"Location": "https://example.net/"})
        if failure == "large":
            return httpx.Response(200, json={"output": "x" * MAX_RESPONSE})
        if failure == "precision":
            return httpx.Response(200, content=b'{"output":1.00000000000000001}')
        if failure == "wrong-id":
            return httpx.Response(200, json={"id": "other", "output": None})
        return httpx.Response(200, json={"output": "Bearer PRIVATE"})

    mock_http(monkeypatch, handler)
    item = runner.predict(Case(id="sample", input=None, expected=None))
    assert item.error and "PRIVATE" not in item.model_dump_json()
    assert item.output is None and len(requests) == 1


def test_http_enforces_total_deadline(tmp_path, monkeypatch):
    async def stalled(request):
        await asyncio.sleep(1)
        return httpx.Response(200, json={"output": "late"})

    mock_http(monkeypatch, stalled)
    runner = configure(tmp_path, monkeypatch, timeout_s=0.01)
    item = runner.predict(Case(id="sample", input=None, expected=None))
    assert item.error == "Agent timed out"


def test_output_cannot_replace_storage_or_registry(tmp_path, monkeypatch):
    from agent_eval.__main__ import main

    protected = tmp_path / "protected"
    protected.write_text("unchanged")
    for name in ("EVAL_SQLITE", "EVAL_RUNNERS_FILE", "EVAL_USERS_FILE"):
        monkeypatch.setenv(name, str(protected))
        assert main(["run", "--runner", "demo-v2", "--report", str(protected)]) == 2
        assert protected.read_text() == "unchanged"
    for suffix in ("", "-wal", "-shm", "-journal"):
        project = str(protected) + "." + "a" * 32 + ".sqlite3" + suffix
        assert main(["run", "--runner", "demo-v2", "--report", project]) == 2


def test_sdk_refuses_unsafe_floats():
    from agent_eval import sdk

    report = sdk.run(
        lambda _: 1e20, [{"id": "a", "input": 0, "expected": "value"}], version="test"
    )
    assert report.errors == 1
    assert not report.gate_passed


def test_usage_and_trace_integrity():
    from agent_eval import sdk
    from agent_eval.numbers import checked_json

    cases = [{"id": "a", "input": 0, "expected": "value"}]
    original = sdk.run(lambda _: "value", cases, version="first")
    wrong = original.model_copy(update={"cost_usd": 999.0})
    with pytest.raises(ValueError, match="measurements"):
        sdk.run(lambda _: "value", cases, version="second", baseline=wrong)

    def large_float(_):
        sdk.record_call("lookup", {"account": 1e20})
        return "value"

    result = sdk.run(large_float, cases, version="third")
    assert result.errors == 1
    checked_json(result.model_dump_json().encode())
