from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from hashlib import sha256
from threading import Event
from time import monotonic, sleep

import pytest
from fastapi.testclient import TestClient

from agent_eval import experiments, job_store, jobs, runner
from agent_eval.api import app
from agent_eval.core import case_fingerprint
from agent_eval.models import Prediction

BASE = "/api/experiments"
DRAFT = {"name": "Search", "runner": "demo-v1", "dataset_id": "demo"}


@pytest.fixture
def api(monkeypatch):
    monkeypatch.delenv("EVAL_RUNNERS_FILE", raising=False)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        yield client


def publish(api, **options):
    response = api.post(BASE, json={**DRAFT, **options})
    assert response.status_code == 201, response.text
    return response.json()


def evaluator(api, **options):
    response = api.post(
        "/api/evaluators",
        json={
            "name": "Text",
            "config": {"kind": "offline", "rule": "exact"},
            **options,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


def run(api, path, count=1):
    result = api.post(path + "/launch", json={"repetitions": count})
    assert result.status_code == 202, result.text
    deadline = monotonic() + 10
    while True:
        batch = api.get(path + "/history?limit=1").json()[0]
        assert batch["id"] == result.json()["id"]
        statuses = {item["status"] for item in batch["items"]}
        if statuses == {"completed"}:
            return batch
        assert "failed" not in statuses and monotonic() < deadline, batch
        sleep(0.02)


def test_immutable_revision_and_export(api):
    initial = evaluator(api)
    prompt = "  Answer exactly.\n"
    first = publish(
        api,
        prompt=prompt,
        model="model-a",
        prompt_revision="release-1",
        evaluator_id=initial,
    )
    assert first["revision"] == 1
    assert first["runner_version"] == first["version"] == "v1"
    assert first["prompt_hash"] == sha256(prompt.encode()).hexdigest()
    assert first["dataset_hash"] == case_fingerprint(
        app.state.store.dataset("demo").cases
    )
    assert first["evaluator"]["version"] == 1
    second = publish(
        api,
        previous_id=first["id"],
        runner="demo-v2",
        evaluator_id=evaluator(api, previous_id=initial),
    )
    assert second["revision"] == second["evaluator"]["version"] == 2
    assert second["series_id"] == first["series_id"]
    path = BASE + "/" + first["id"]
    assert api.get(path).json() == first
    assert api.post(BASE, json={**DRAFT, "name": "SEARCH"}).status_code == 409
    stale = {**DRAFT, "previous_id": first["id"]}
    assert api.post(BASE, json=stale).status_code == 409
    assert api.post(BASE, json={**stale, "name": "Other"}).status_code == 422
    assert len(api.get(BASE).json()) == 2
    assert not api.get("/api/jobs").json()
    app.state.store.catalog["demo"].cases[0].input = "changed"
    download = api.get(path + "/export")
    assert "attachment" in download.headers["Content-Disposition"]
    assert download.json()["experiment"] == first
    assert download.json()["dataset"]["cases"][0]["input"] != "changed"
    assert api.post(path + "/launch", json={}).status_code == 409
    assert not api.get(path + "/history").json()


def test_repetitions_links_and_paging(api):
    snapshot = publish(
        api,
        runner="demo-v2",
        version="Candidate",
        min_pass=0.9,
        model="annotation",
        prompt="metadata",
        evaluator_id=evaluator(api),
    )
    path = BASE + "/" + snapshot["id"]
    batch = run(api, path, 3)
    keys = [item["run_id"] for item in batch["items"]]
    assert len(set(keys)) == 3
    links = experiments.run_links(app.state.store)
    for ordinal, item in enumerate(batch["items"], 1):
        assert item["ordinal"] == ordinal and item["job_id"] == item["run_id"]
        assert item["summary"]["evaluator_id"] == snapshot["evaluator_id"]
        assert links[item["run_id"]]["batch_id"] == batch["id"]
        job = api.get("/api/jobs/" + item["job_id"]).json()
        assert job["version"] == "Candidate" and job["runner_version"] == "v2"
        assert job["min_pass"] == 0.9 and "prompt" not in job and "model" not in job
    assert run(api, path)["id"] != batch["id"]
    assert api.get(path + "/history?offset=1&limit=1").json() == [batch]
    assert api.get(path + "/export").json()["batches"][1] == batch


def test_rescore_reuses_evidence_without_agent_or_live_dataset(api, monkeypatch):
    first = publish(api)
    path = BASE + "/" + first["id"]
    source = run(api, path)["items"][0]["run_id"]
    other = BASE + "/" + publish(api, name="Another")["id"]
    old = api.get("/api/runs/" + source).json()
    monkeypatch.setattr(runner, "resolve", lambda *_: pytest.fail("agent accessed"))
    monkeypatch.setattr(
        runner.Runner, "predict", lambda *_: pytest.fail("agent called")
    )
    app.state.store.catalog.clear()
    rule = evaluator(api)
    payload = {"run_id": source, "evaluator_id": rule}
    assert api.post(other + "/rescore", json=payload).status_code == 404
    assert (
        api.post(
            path + "/rescore", json={"run_id": source, "evaluator_id": None}
        ).status_code
        == 422
    )
    result = api.post(path + "/rescore", json=payload)
    assert result.status_code == 201, result.text
    batch = result.json()
    assert batch["kind"] == "rescore" and batch["source_run_id"] == source
    item = batch["items"][0]
    assert item["job_id"] is None and item["run_id"] != source
    new = api.get("/api/runs/" + item["run_id"]).json()
    assert new["evaluator_id"] == rule
    revision = api.get(path + "/export").json()["evaluators"][0]
    assert revision["id"] == rule and revision["config"]["rule"] == "exact"
    for before, after in zip(old["results"], new["results"], strict=True):
        assert before["prediction"] == after["prediction"]
        assert before["case"] == after["case"]
        assert after["metric_score"] is not None
    assert api.get("/api/runs/" + source).json() == old
    assert len(api.get("/api/jobs").json()) == 1
    assert experiments.run_links(app.state.store)[new["id"]]["source_run_id"] == source
    again = api.post(
        path + "/rescore", json={"run_id": new["id"], "evaluator_id": None}
    )
    assert again.json()["items"][0]["summary"]["pass_rate"] == old["pass_rate"]


def test_validation_and_runner_drift(api, monkeypatch):
    for invalid in (
        {"version": " "},
        {"runner": "missing"},
        {"model": " "},
        {"url": "local"},
        {"dataset_id": "internhub"},
        {"revision": 3},
        {"prompt": "!" * 32001},
    ):
        assert api.post(BASE, json={**DRAFT, **invalid}).status_code == 422
    assert api.post(BASE, json={**DRAFT, "previous_id": "unknown"}).status_code == 404
    path = BASE + "/" + publish(api)["id"]
    for count in (False, 0, 11, 1.5, "2"):
        assert (
            api.post(path + "/launch", json={"repetitions": count}).status_code == 422
        )
    changed = replace(runner.resolve("demo-v1"), version="other")
    monkeypatch.setattr(runner, "resolve", lambda *_: changed)
    assert api.post(path + "/launch", json={}).status_code == 409
    assert not api.get("/api/jobs").json()


def test_http_target_is_pinned_without_exposing_credentials(api, tmp_path, monkeypatch):
    config = tmp_path / "runners.json"
    monkeypatch.setenv("EVAL_RUNNERS_FILE", str(config))
    monkeypatch.setenv("TEST_TOKEN", "private-credential")
    endpoint = '{"bot":{"version":"v1","url":"https://agent.invalid/a","token_env":"TEST_TOKEN"}}'
    config.write_text(endpoint)
    snapshot = publish(api, runner="bot")
    path = BASE + "/" + snapshot["id"]
    store = app.state.store
    plan = jobs.prepare(store, jobs.JobInput(dataset_id="demo", runner="bot"))
    job_store.insert(store, "stopped", plan.spec)
    job_store.transition(store, "stopped", "queued", "cancelled")
    monkeypatch.setenv("TEST_TOKEN", "rotated")
    assert (
        jobs.prepare(
            store, jobs.JobInput(dataset_id="demo", runner="bot")
        ).spec.runner_hash
        == snapshot["runner_hash"]
    )
    for changed in (
        endpoint.replace('/a"', '/b"'),
        endpoint.replace("TEST_TOKEN", "OTHER_TOKEN"),
        endpoint.replace('"url"', '"timeout_s":1,"url"'),
    ):
        config.write_text(changed)
        assert api.post(path + "/launch", json={}).status_code == 409
        assert api.post("/api/jobs/stopped/resume").status_code == 409
    content = api.get(path + "/export").text
    assert all(
        value not in content
        for value in ("agent.invalid", "TEST_TOKEN", "private-credential")
    )


def test_reserved_report_id_cannot_be_imported(api):
    path = BASE + "/" + publish(api)["id"]
    source = run(api, path)["items"][0]["run_id"]
    store = app.state.store
    report = store.report(source)
    store.save(report, if_absent=True)
    spec = jobs.prepare(store, jobs.JobInput(dataset_id="demo", runner="demo-v1")).spec
    job_store.insert(store, "reserved", spec)
    job_store.transition(store, "reserved", "queued", "cancelled")
    report.id = "reserved"
    with pytest.raises(ValueError, match="reserved"):
        store.save(report, if_absent=True)
    assert api.get("/api/runs/reserved").status_code == 404


def test_retry_link_and_frozen_case_order(api, monkeypatch):
    path = BASE + "/" + publish(api)["id"]
    cases = app.state.store.catalog["demo"].cases
    order = [c.id for c in cases]
    cases.reverse()
    original = runner.Runner.predict

    def fail_one(self, case):
        if case.id == order[0]:
            return Prediction(id=case.id, error="Agent timed out")
        return original(self, case)

    monkeypatch.setattr(runner.Runner, "predict", fail_one)
    source = run(api, path)["items"][0]["run_id"]
    monkeypatch.setattr(runner.Runner, "predict", original)
    retry = api.post(f"/api/jobs/{source}/retry").json()["id"]
    deadline = monotonic() + 10
    while api.get(f"/api/jobs/{retry}").json()["status"] != "completed":
        assert monotonic() < deadline
        sleep(0.02)
    history = api.get(path + "/history").json()
    assert [b["kind"] for b in history] == ["retry", "run"]
    assert experiments.run_links(app.state.store)[retry]["source_run_id"] == source
    for key in (source, retry):
        assert [r.case.id for r in app.state.store.report(key).results] == order
    assert (
        api.post(
            path + "/rescore", json={"run_id": retry, "evaluator_id": evaluator(api)}
        ).status_code
        == 201
    )


def test_no_orphans_if_batch_recording_fails(api, monkeypatch):
    path = BASE + "/" + publish(api)["id"]
    source = run(api, path)["items"][0]["run_id"]

    def fail(*args):
        raise ValueError("recording failed")

    monkeypatch.setattr(experiments, "_record", fail)
    assert api.post(path + "/launch", json={"repetitions": 2}).status_code == 422
    payload = {"run_id": source, "evaluator_id": evaluator(api)}
    assert api.post(path + "/rescore", json=payload).status_code == 422
    assert len(api.get("/api/jobs").json()) == 1
    assert len(api.get("/api/runs").json()) == 1
    assert len(api.get(path + "/history").json()) == 1


def test_concurrent_publish_and_queue_capacity(api, monkeypatch):
    source = publish(api)
    path = BASE + "/" + source["id"]

    def save(prompt):
        body = {**DRAFT, "previous_id": source["id"], "prompt": prompt}
        return api.post(BASE, json=body).status_code

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(save, ["first", "second"])) == [201, 409]
    assert len(api.get(BASE).json()) == 2
    with monkeypatch.context() as patch:
        patch.setattr(app.state.jobs, "stops", {str(i): Event() for i in range(31)})
        response = api.post(path + "/launch", json={"repetitions": 2})
        assert response.status_code == 429
    assert not api.get("/api/jobs").json()
    assert not api.get(path + "/history").json()
