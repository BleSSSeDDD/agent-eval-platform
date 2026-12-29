import json

import httpx
import pytest
from fastapi.testclient import TestClient

from agent_eval import evaluators
from agent_eval.api import app

PATH = "/api/evaluators"
EXACT = {"kind": "offline", "rule": "exact"}
F1 = {"kind": "python", "metric": "token-f1", "metric_version": "1"}


@pytest.fixture
def api(monkeypatch):
    for key in ("OLLAMA_MODELS", "EVAL_RUNNERS_FILE"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(evaluators, "_metrics", evaluators._metrics.copy())
    with TestClient(app, base_url="http://127.0.0.1") as client:
        yield client


def publish(api, config, **options):
    payload = {"name": "Answer check", "config": config, **options}
    response = api.post(PATH, json=payload)
    assert response.status_code == 201, response.text
    return response.json()


def trial(api, config, expected, output, **case):
    body = {
        "config": config,
        "case": {"id": "test", "input": "prompt", "expected": expected, **case},
        "prediction": {"id": "test", "output": output},
    }
    response = api.post(PATH + "/test", json=body)
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.parametrize("config", [EXACT, F1])
def test_zero_threshold_cannot_turn_a_zero_score_into_a_pass(api, config):
    config = {**config, "threshold": 0}
    assert (
        api.post(PATH, json={"name": "Never fails", "config": config}).status_code
        == 422
    )
    response = api.post(
        PATH + "/test",
        json={
            "config": config,
            "case": {"id": "a", "input": None, "expected": "one"},
            "prediction": {"id": "a", "output": "two"},
        },
    )
    assert response.status_code == 422
    assert not api.get(PATH).json()


def test_overlap_v2_keeps_signs_and_structured_types(api):
    config = {**F1, "metric_version": "2"}
    for expected, actual in [
        ("100", "-100"),
        ("10.0", "10 0"),
        (True, "true"),
        ({"k": 1}, {"k": -1}),
    ]:
        assert not trial(api, config, expected, actual)["passed"]
    assert trial(api, config, "Tax −100", "tax -100")["passed"]
    # Existing revisions keep their tokenizer.
    assert trial(api, F1, "100", "-100")["passed"]


def test_version_history_and_conflicting_publications(api):
    first = publish(api, EXACT)
    draft = {"name": first["name"], "config": F1, "previous_id": first["id"]}
    assert api.post(PATH, json={**draft, "previous_id": "missing"}).status_code == 404
    assert api.post(PATH, json={**draft, "name": "Other"}).status_code == 422
    second = publish(api, F1, previous_id=first["id"])
    assert second["version"] == 2 and second["previous_id"] == first["id"]
    assert api.post(PATH, json=draft).status_code == 409
    duplicate = {"name": " answer CHECK ", "config": F1}
    assert api.post(PATH, json=duplicate).status_code == 409
    assert api.get(PATH).json() == [second, first]
    version = PATH + "/" + first["id"]
    assert api.get(version).json() == first
    assert api.put(version, json=draft).status_code == 405
    assert api.delete(version).status_code == 405
    assert api.get(PATH + "/missing").status_code == 404


@pytest.mark.parametrize(
    ("config", "reference", "answer", "score", "passed"),
    [
        (EXACT, {"x": "ß", "y": 2}, {"y": 2, "x": "SS"}, 1, True),
        (EXACT, True, 1, 0, False),
        ({**EXACT, "case_sensitive": True}, "Word", "word", 0, False),
        ({**EXACT, "rule": "contains"}, "Paris", "In Paris.", 1, True),
        ({**EXACT, "rule": "contains"}, "", "some text", 0, False),
        (
            {**EXACT, "rule": "keywords", "keywords": ["дом", "сад"], "threshold": 0.5},
            "unused",
            "Дом",
            0.5,
            True,
        ),
        (F1, "cat cat dog", "Cat dog dog", 2 / 3, False),
        ({**F1, "threshold": 0.66}, "cat cat dog", "Cat dog dog", 2 / 3, True),
    ],
)
def test_trial_scoring_without_persistence(
    api, config, reference, answer, score, passed
):
    row = trial(api, config, reference, answer)
    assert row["metric_score"] == pytest.approx(score)
    assert row["passed"] is passed and row["judge_ok"] is passed
    assert not api.get(PATH).json() and not api.get("/api/runs").json()


@pytest.mark.parametrize(
    "config",
    [
        {**EXACT, "rule": "keywords"},
        {**EXACT, "rule": "keywords", "keywords": [" A ", "a"]},
        {**EXACT, "keywords": ["unexpected"]},
        {**EXACT, "threshold": 1.01},
        {**EXACT, "threshold": True},
        {**F1, "metric_version": "unregistered"},
        {**F1, "source": "not allowed"},
        {"kind": "ollama", "model": "unconfigured", "rubric": "Check facts"},
    ],
)
def test_invalid_config_never_saved(api, config):
    response = api.post(PATH, json={"name": "Invalid", "config": config})
    assert response.status_code == 422
    assert api.get(PATH).json() == []


def test_trial_rejects_mismatched_ids(api):
    payload = {
        "config": EXACT,
        "case": {"id": "test", "input": "", "expected": "x"},
        "prediction": {"id": "wrong", "output": "x"},
    }
    assert api.post(PATH + "/test", json=payload).status_code == 422


def test_python_registry_protects_evidence_and_tool_checks(api):
    def score(case, prediction):
        case.expected.clear()
        prediction.output.clear()
        return 0.75

    evaluators.register_metric("overlap", "v2", score)
    with pytest.raises(ValueError):
        evaluators.register_metric("overlap", "v2", score)
    options = api.get(PATH + "/options").json()
    assert {"name": "overlap", "version": "v2"} in options["metrics"]
    config = {**F1, "metric": "overlap", "metric_version": "v2", "threshold": 0.75}
    row = trial(api, config, [1], [2], calls=[{"name": "lookup", "arguments": {}}])
    assert row["case"]["expected"] == [1] and row["prediction"]["output"] == [2]
    assert row["judge_ok"] and not row["calls_ok"] and not row["passed"]
    assert not row["output_ok"] and row["metric_score"] == 0.75


@pytest.mark.parametrize("bad_score", [None, "0.5", True, -0.5, 1.1, float("nan")])
def test_bad_python_metric_is_an_error_not_a_score(api, bad_score):
    evaluators.register_metric("bad", "1", lambda *_: bad_score)
    row = trial(api, {**F1, "metric": "bad"}, "A", "A")
    assert row["judge_error"] and row["judge_ok"] is None
    assert "metric_score" not in row and not row["passed"]


def test_ollama_rubric_and_unavailable_revision(api, monkeypatch):
    monkeypatch.setenv("OLLAMA_MODELS", " sample,other,sample ")
    assert api.get(PATH + "/options").json()["models"] == ["sample", "other"]
    config = {"kind": "ollama", "model": "other", "rubric": "Accept paraphrases."}
    saved = publish(api, config)
    requests = []

    def respond(url, **kwargs):
        requests.append(kwargs["json"])
        return httpx.Response(
            200,
            request=httpx.Request("POST", url),
            json={
                "done": True,
                "message": {"content": '{"passed":true,"reason":"ok"}'},
            },
        )

    monkeypatch.setattr(httpx, "post", respond)
    row = trial(api, config, "one", "1")
    assert row["passed"] and row["metric_score"] == 1 and row["reason"] == "ok"
    assert len(requests) == 1 and requests[0]["model"] == "other"
    system, data = requests[0]["messages"]
    assert config["rubric"] in system["content"]
    assert json.loads(data["content"])["answer"] == "1"
    monkeypatch.delenv("OLLAMA_MODELS")
    assert not api.get(PATH + "/" + saved["id"]).json()["available"]
    assert (
        evaluators.revision(app.state.store, saved["id"]).config.rubric
        == config["rubric"]
    )
    with pytest.raises(ValueError, match="model unavailable"):
        evaluators.resolve(app.state.store, saved["id"])


def test_runs_pin_evaluator_and_reject_mixed_baselines(api, monkeypatch):
    first = publish(api, {**F1, "threshold": 0.6})
    second = publish(api, EXACT, previous_id=first["id"])
    case = {"id": "a", "input": "Question", "expected": "Hello world"}
    dataset = api.post("/api/datasets", json={"name": "Test", "cases": [case]}).json()
    payload = {
        "dataset_id": dataset["id"],
        "version": "agent",
        "evaluator_id": first["id"],
        "predictions": [{"id": "a", "output": "Hello"}],
    }
    response = api.post("/api/runs", json=payload)
    assert response.status_code == 201, response.text
    baseline = response.json()
    assert baseline["evaluator_version"] == 1 and baseline["evaluator_threshold"] == 0.6
    assert baseline["evaluator_name"] == first["name"] and baseline["gate_passed"]
    row = baseline["results"][0]
    assert row["evaluator_id"] == first["id"] and row["passed"] and not row["output_ok"]
    assert row["metric_score"] == pytest.approx(2 / 3)
    run = "/api/runs/" + baseline["id"]
    assert api.get(run + "/export").json() == baseline
    payload["baseline_id"] = baseline["id"]
    payload["predictions"][0]["output"] = "bye"
    assert api.post("/api/runs", json=payload).json()["regressions"] == ["a"]
    payload["evaluator_id"] = second["id"]
    assert api.post("/api/runs", json=payload).status_code == 422
    del payload["baseline_id"]
    other = api.post("/api/runs", json=payload).json()
    assert api.get(run + "/compare/" + other["id"]).status_code == 422
    monkeypatch.setenv("OLLAMA_MODEL", "fake")
    assert api.post("/api/runs", json={**payload, "judge": True}).status_code == 422
    assert len(api.get("/api/runs").json()) == 3


def test_metric_failure_excludes_comparison_and_never_leaks_errors(api):
    def broken(case, prediction):
        if prediction.output == "ok":
            return 1
        raise RuntimeError("PRIVATE")

    evaluators.register_metric("broken", "1", broken)
    saved = publish(api, {**F1, "metric": "broken"})
    case = {"id": "a", "input": "Question", "expected": "ok"}
    dataset = api.post("/api/datasets", json={"name": "Test", "cases": [case]}).json()
    payload = {
        "dataset_id": dataset["id"],
        "version": "agent",
        "evaluator_id": saved["id"],
        "min_pass": 0,
        "predictions": [{"id": "a", "output": "ok"}],
    }
    payload["baseline_id"] = api.post("/api/runs", json=payload).json()["id"]
    payload["predictions"][0]["output"] = "bad"
    failed = api.post("/api/runs", json=payload).json()
    assert failed["errors"] == 1 and failed["scored"] == 0 and not failed["gate_passed"]
    assert failed["excluded"] == ["a"] and failed["regressions"] == []
    assert "PRIVATE" not in str(failed)


def test_exact_keeps_field_names_and_normalizes_nested_text(api):
    assert trial(api, EXACT, {"a": 1, "b": 2}, {"A": 1, "b": 2})["passed"] is False
    assert trial(api, EXACT, {"a": 1, "b": 2}, {"a": 1, "B": 2})["passed"] is False
    assert trial(api, EXACT, {"name": ["Alice"]}, {"name": ["ALICE"]})["passed"] is True


def test_near_miss_preserves_threshold_precision(api):
    config = {
        "kind": "offline",
        "rule": "keywords",
        "keywords": ["a", "b", "c"],
        "threshold": 0.666667,
    }
    row = trial(api, config, "abc", "ab")
    assert not row["passed"] and str(2 / 3) in row["reason"]
