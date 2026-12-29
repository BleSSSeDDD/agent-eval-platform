from contextlib import nullcontext
from unittest.mock import Mock

import httpx
import pytest

from agent_eval.core import evaluate
from agent_eval.integrations import Ollama, export_traces
from agent_eval.models import Case, Dataset, RunInput


def sample(judge=None):
    data = Dataset(id="d", name="d", cases=[Case(id="a", input="x", expected=1)])
    payload = RunInput(
        dataset_id="d", version="test", judge=bool(judge), predictions=[{"id": "a", "output": 0}]
    )
    return evaluate(data, payload, judge=judge)


def test_deterministic_failure_overrides_judge(monkeypatch):
    def respond(url, *, json, **kwargs):
        assert url == "http://127.0.0.1:11434/api/chat"
        assert json["model"] == "local" and json["options"]["temperature"] == 0
        return httpx.Response(
            200,
            request=httpx.Request("POST", url),
            json={"done": True, "message": {"content": '{"passed":true,"reason":"ok"}'}},
        )

    monkeypatch.setenv("OLLAMA_MODEL", "local")
    monkeypatch.delenv("OLLAMA_BASE_URL", raising=False)
    monkeypatch.setattr(httpx, "post", respond)
    report = sample(Ollama())
    assert report.results[0].judge_ok and not report.gate_passed


@pytest.mark.parametrize(
    "content",
    [
        '{"done":true,"message":{"content":"{\\"passed\\":false,\\"passed\\":true,\\"reason\\":\\"ok\\"}"}}',
        '{"done":false,"done":true,"message":{"content":"{\\"passed\\":true,\\"reason\\":\\"ok\\"}"}}',
        '{"done":true,"message":{"content":"{\\"passed\\":true,\\"reason\\":\\"   \\"}"}}',
        '{"done":true,"done_reason":"length","message":{"content":"{\\"passed\\":true,\\"reason\\":\\"ok\\"}"}}',
    ],
)
def test_ambiguous_judge_responses_never_count_as_a_vote(monkeypatch, content):
    response = httpx.Response(200, request=httpx.Request("POST", "http://localhost"), content=content)
    monkeypatch.setattr(httpx, "post", Mock(return_value=response))
    result = sample(Ollama(model="local")).results[0]
    assert result.judge_ok is None and result.judge_error


def test_trace_export_requires_explicit_destination(monkeypatch):
    sdk = pytest.importorskip("langfuse")
    factory = Mock()
    factory.return_value.start_as_current_observation.return_value = nullcontext()
    monkeypatch.setattr(sdk, "Langfuse", factory)
    report = sample()
    export_traces(report)
    factory.assert_not_called()
    monkeypatch.setenv("LANGFUSE_BASE_URL", "http://127.0.0.1:3000")
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "public")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "secret")
    export_traces(report)
    factory.assert_called_once_with(base_url="http://127.0.0.1:3000")
    factory.return_value.score_current_trace.assert_called_once_with(name="passed", value=0)
    factory.return_value.flush.assert_called_once()
