from datetime import datetime
from time import monotonic, sleep

import httpx
import pytest
from fastapi.testclient import TestClient

from agent_eval.api import app
from agent_eval.core import evaluate
from agent_eval.models import RunInput

PATH = "/api/analytics"


@pytest.fixture
def api(monkeypatch):
    monkeypatch.delenv("EVAL_RUNNERS_FILE", raising=False)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        yield client


@pytest.fixture
def dataset(api):
    cases = [{"id": name, "input": "private", "expected": True} for name in "abc"]
    return api.post("/api/datasets", json={"name": "Checks", "cases": cases}).json()[
        "id"
    ]


def run(api, dataset, outputs, *, version="draft", **options):
    predictions = []
    for case, output in zip("abc", outputs, strict=True):
        usage = {"input_tokens": 0, "output_tokens": 2, "cost_usd": 0, "latency_ms": 5}
        if isinstance(output, dict):
            predictions.append({"id": case, **output})
        else:
            predictions.append({"id": case, "output": output, **usage})
    result = api.post(
        "/api/runs",
        json={
            "dataset_id": dataset,
            "version": version,
            "predictions": predictions,
            **options,
        },
    )
    assert result.status_code == 201, result.text
    return result.json()["id"]


def view(api, **params):
    result = api.get(PATH, params=params)
    assert result.status_code == 200, result.text
    assert "private" not in result.text
    return result.json()


def test_cost_delta_ignores_roundoff_without_hiding_small_amounts(api, dataset):
    for parts in ([0.3, 0, 0], [0.1, 0.2, 0], [0, 0, 0], [1e-14, 0, 0]):
        run(api, dataset, [{"output": True, "cost_usd": x} for x in parts])
    runs = view(api)["runs"]
    assert runs[1]["delta"]["cost_usd"] == 0
    small = view(api, baseline_id=runs[2]["id"])["runs"][-1]
    assert small["delta"]["cost_usd"] == 1e-14


def test_baseline_order_uses_instants_and_dataset_index(api, dataset):
    store = app.state.store
    key = run(api, dataset, [True] * 3)
    sample = store.report(key)
    for version, stamp in (
        ("earlier", "2020-05-01T10:00+05:00"),
        ("later", "2020-05-01T08:00Z"),
    ):
        sample.id = version
        sample.created_at = datetime.fromisoformat(stamp)
        store.save(sample)
    assert view(api)["baseline"]["id"] == "earlier"
    with store.session() as sql:
        sql("UPDATE eval_runs SET summary='unreadable'")
    assert not view(api, dataset_id="elsewhere")["runs"]


def test_indexed_changes_missing_values_and_real_zeros(api, dataset, monkeypatch):
    assert not view(api)["runs"]
    first = run(api, dataset, [False, True, True])
    second = run(api, dataset, [True, False, {"error": "private agent failure"}])
    third = run(
        api,
        dataset,
        [
            True,
            True,
            {
                "output": True,
                "latency_ms": 17,
                "cost_usd": 0.003,
                "input_tokens": 3,
                "output_tokens": 5,
            },
        ],
        version="candidate",
    )
    store = app.state.store
    monkeypatch.setattr(store, "report", lambda *_: pytest.fail("read report body"))
    with store.session() as sql:
        sql("UPDATE eval_runs SET body='unreadable'")
        sql("UPDATE eval_headers SET header='unreadable'")
        sql("UPDATE eval_results SET result='unreadable'")
    data = view(api)
    assert [r["id"] for r in data["runs"]] == [first, second, third]
    baseline, partial, last = data["runs"]
    assert data["baseline"] == baseline
    assert baseline["cost_usd"] == baseline["input_tokens"] == 0
    assert baseline["delta"] is baseline["changes"] is None
    assert partial["changes"] == {"improvements": 1, "regressions": 1, "excluded": 1}
    assert partial["model_errors"] == partial["errors"] == 1
    assert partial["judge_errors"] == 0
    assert partial["coverage"] == 2 / 3
    assert partial["delta"]["coverage"] == pytest.approx(-1 / 3)
    for metric in (
        "p95_latency_ms",
        "input_tokens",
        "output_tokens",
        "tokens",
        "cost_usd",
    ):
        assert partial[metric] is partial["delta"][metric] is None
    assert last["p95_latency_ms"] == 17
    assert last["delta"]["p95_latency_ms"] == 12
    assert last["delta"]["pass_rate"] == pytest.approx(1 / 3)
    assert last["delta"]["tokens"] == 6 and last["tokens"] == 12
    assert last["delta"]["cost_usd"] == 0.003
    reverse = view(api, baseline_id=third)["runs"][0]
    assert reverse["changes"] == {"improvements": 0, "regressions": 1, "excluded": 0}
    assert reverse["delta"]["cost_usd"] == -0.003


def test_snapshot_scoring_and_dataset_isolation(api, dataset):
    store = app.state.store
    original = run(api, dataset, [True] * 3)
    previous = None
    for _ in range(2):
        rule = api.post(
            "/api/evaluators",
            json={
                "name": "Accuracy",
                "previous_id": previous,
                "config": {"kind": "offline", "rule": "exact"},
            },
        ).json()
        previous = rule["id"]
        run(api, dataset, [True] * 3, evaluator_id=previous)
    payload = RunInput(
        dataset_id=dataset,
        version="draft",
        predictions=[r.prediction for r in store.report(original).results],
    )
    updated = store.dataset(dataset)
    updated.cases[0].expected = False
    changed = evaluate(updated, payload)
    store.save(changed)

    def unavailable(case, prediction):
        raise httpx.TimeoutException("private")

    payload.judge = True
    for model in ("local-a", "local-b"):
        unavailable.model = model
        judge = evaluate(updated, payload, judge=unavailable)
        store.save(judge)
    advisory = view(api, baseline_id=judge.id)["baseline"]
    assert advisory["judge_errors"] == 3 and advisory["coverage"] == 1
    demo = api.post("/api/runs", json={"dataset_id": "demo", "version": "v1"}).json()[
        "id"
    ]
    assert view(api)["baseline"]["id"] == demo
    result = view(api, baseline_id=original)
    assert result["dataset_id"] == dataset and result["total"] == 1
    assert len(result["groups"]) == 6
    assert sum(group["active"] for group in result["groups"]) == 1
    assert all(group["count"] == 1 for group in result["groups"])
    assert view(api, dataset_id="demo")["total"] == 1
    assert (
        api.get(
            PATH, params={"baseline_id": original, "dataset_id": "demo"}
        ).status_code
        == 422
    )
    assert api.get(PATH, params={"baseline_id": "absent"}).status_code == 404
    for params in (
        {"limit": 0},
        {"limit": 51},
        {"offset": -1},
        {"baseline_id": "../bad"},
    ):
        assert api.get(PATH, params=params).status_code == 422


def test_pagination_offscreen_baseline_and_spread(api, dataset):
    ids = [run(api, dataset, [value] * 3) for value in (True, False, True, False)]
    latest = view(api, limit=2)
    assert [r["id"] for r in latest["runs"]] == ids[2:]
    assert latest["total"] == 4 and latest["baseline"]["id"] == ids[0]
    assert latest["runs"][-1]["delta"]["pass_rate"] == -1
    (version,) = latest["versions"]
    assert version["count"] == 4 and version["mean"] == 0.5 and version["spread"] == 1
    older = view(api, limit=2, offset=2, baseline_id=ids[-1])
    assert [r["id"] for r in older["runs"]] == ids[:2]
    assert older["runs"][0]["delta"]["pass_rate"] == 1
    assert view(api, limit=2, offset=100)["offset"] == 2


def test_experiment_series_revision_and_rescores(api):
    options = {
        "name": "Release",
        "runner": "demo-v1",
        "dataset_id": "demo",
        "version": "same",
    }
    first = api.post("/api/experiments", json=options).json()["id"]
    second = api.post(
        "/api/experiments", json={**options, "previous_id": first}
    ).json()["id"]
    for key in (first, second):
        path = "/api/experiments/" + key
        launch = api.post(path + "/launch", json={"repetitions": 2})
        assert launch.status_code == 202
        deadline = monotonic() + 10
        while True:
            items = api.get(path + "/history").json()[0]["items"]
            if all(item["run_id"] for item in items):
                break
            assert monotonic() < deadline, items
            sleep(0.02)
    original = items[0]["run_id"]
    alternate = api.post(
        "/api/evaluators",
        json={"name": "Accuracy", "config": {"kind": "offline", "rule": "exact"}},
    ).json()["id"]
    source = original
    for rule in (alternate, None):
        batch = api.post(
            path + "/rescore", json={"run_id": source, "evaluator_id": rule}
        ).json()
        source = batch["items"][0]["run_id"]
    data = view(api, series_id=first, baseline_id=original)
    assert data["total"] == 5
    assert sorted(group["count"] for group in data["groups"]) == [1, 5]
    assert len(data["versions"]) == 2
    assert all(v["count"] == 2 and v["spread"] == 0 for v in data["versions"])
    assert view(api, experiment_id=first)["total"] == 2
    latest = view(api, experiment_id=second, baseline_id=original, limit=1)
    assert latest["versions"][0]["count"] == 2
    revision = view(api, experiment_id=second, baseline_id=source)
    assert (
        revision["total"] == 3
        and revision["baseline"]["experiment"]["kind"] == "rescore"
    )
    assert (
        api.get(
            PATH, params={"experiment_id": first, "baseline_id": source}
        ).status_code
        == 422
    )


def test_legacy_backfill_is_bounded_and_prioritizes_selected_baseline(api, dataset):
    keys = [run(api, dataset, [True] * 3) for _ in range(11)]
    with app.state.store.session() as sql:
        sql("DELETE FROM eval_results")
        sql("DELETE FROM eval_headers")
    first = view(api, baseline_id=keys[0])
    assert first["pending"] == 1 and first["total"] == 10
    assert first["baseline"]["id"] == keys[0]
    assert view(api)["total"] == 11
