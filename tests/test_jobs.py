from collections import Counter
from threading import Event
from time import monotonic, sleep

import httpx
import pytest
from fastapi.testclient import TestClient

from agent_eval import job_store, jobs, runner
from agent_eval.api import app
from agent_eval.integrations import Ollama, Verdict
from agent_eval.models import Prediction
from agent_eval.store import Store


@pytest.fixture(autouse=True)
def registry(monkeypatch):
    monkeypatch.delenv("EVAL_RUNNERS_FILE", raising=False)


def client():
    return TestClient(app, base_url="http://127.0.0.1")


def start(api, **options):
    payload = {"runner": "demo-v2", "dataset_id": "demo", **options}
    response = api.post("/api/jobs", json=payload)
    assert response.status_code == 202, response.text
    return "/api/jobs/" + response.json()["id"]


def until(api, path, status="completed"):
    deadline = monotonic() + 10
    while True:
        job = api.get(path).json()
        if job["status"] == status:
            return job
        assert monotonic() < deadline and job["status"] != "failed", job
        sleep(0.02)


def test_job_baseline_and_preflight():
    with client() as api:
        previous = until(api, start(api, runner="demo-v1"))
        assert previous["errors"] == 0
        baseline = previous["run_id"]
        path = start(api, baseline_id=baseline, version="candidate", min_pass=0.95)
        job = until(api, path)
        assert job["completed"] == job["total"] == 4
        report = api.get("/api/runs/" + job["run_id"]).json()
        assert report["version"] == "candidate" and report["baseline_id"] == baseline
        assert report["improvements"] == ["by-city", "no-match"]
        assert report["min_pass"] == 0.95 and report["gate_passed"]
        assert api.get("/api/jobs?limit=1").json()[0]["id"] == job["id"]
        assert api.get("/api/jobs?offset=1").json()[0]["id"] == previous["id"]
        assert api.get("/api/jobs/missing").status_code == 404
        for action in ("cancel", "resume", "retry"):
            assert api.post(f"{path}/{action}").status_code == 409
        for options in (
            {"concurrency": 0},
            {"concurrency": 9},
            {"concurrency": True},
            {"judge": True},
            {"dataset_id": "internhub"},
            {"runner": "unknown"},
            {"runner": "module:function"},
            {"url": "http://example.org"},
        ):
            response = api.post(
                "/api/jobs", json={"runner": "demo-v1", "dataset_id": "demo", **options}
            )
            assert response.status_code == 422, response.text
        assert len(api.get("/api/jobs").json()) == 2


def test_cancel_limits_inflight_and_resume_preserves_results(monkeypatch):
    calls = Counter()
    release, full = Event(), Event()

    def predict(self, case):
        calls[case.id] += 1
        if len(calls) == 2:
            full.set()
        assert release.wait(10)
        return Prediction(id=case.id, output=None)

    monkeypatch.setattr(runner.Runner, "predict", predict)
    with client() as api:
        try:
            path = start(api, concurrency=2)
            assert full.wait(5)
            queued = start(api, concurrency=1)
            assert api.post(queued + "/cancel").json()["status"] == "cancelled"
            assert not app.state.jobs.pending
            assert api.post(path + "/cancel").json()["status"] == "cancelling"
            assert api.post(path + "/resume").status_code == 409
        finally:
            release.set()
        stopped = until(api, path, "cancelled")
        assert stopped["completed"] == 2 and not api.get("/api/runs").json()
    with client() as api:
        assert len(calls) == 2
        assert api.post(path + "/resume").status_code == 202
        assert until(api, path)["completed"] == 4
        assert len(calls) == 4 and set(calls.values()) == {1}
        assert api.get(queued).json()["status"] == "cancelled"


def test_retry_reuses_predictions_and_verdicts(monkeypatch):
    calls, grades = Counter(), Counter()
    monkeypatch.setenv("OLLAMA_MODEL", "judge")

    def predict(self, case):
        calls[case.id] += 1
        if case.id == "by-city" and calls[case.id] == 1:
            return Prediction(id=case.id, error="Agent timed out")
        return Prediction(id=case.id, output=None, input_tokens=2)

    def judge(self, case, prediction):
        grades[case.id] += 1
        if case.id == "by-skill" and grades[case.id] == 1:
            raise httpx.ReadTimeout("PRIVATE")
        return Verdict(passed=False, reason="advisory")

    monkeypatch.setattr(runner.Runner, "predict", predict)
    monkeypatch.setattr(Ollama, "__call__", judge)
    with client() as api:
        path = start(api, judge=True, concurrency=1)
        original = until(api, path)
        assert original["errors"] == 2 and set(original["issues"]) == {
            "by-city",
            "by-skill",
        }
        assert "PRIVATE" not in str(original)
    with client() as api:
        monkeypatch.setenv("OLLAMA_MODEL", "different")
        assert api.post(path + "/retry").status_code == 409
        monkeypatch.setenv("OLLAMA_MODEL", "judge")
        child = api.post(path + "/retry").json()
        assert child["completed"] == 2 and child["retry_of"] == original["id"]
        final = until(api, "/api/jobs/" + child["id"])
        assert final["errors"] == 0 and final["id"] != original["id"]
        assert calls == {"by-city": 2, "by-skill": 1, "no-match": 1, "no-detail": 1}
        assert grades == {"by-city": 1, "by-skill": 2, "no-match": 1, "no-detail": 1}
        report = api.get("/api/runs/" + final["run_id"]).json()
        assert report["input_tokens"] == 8
        assert all(r["reason"] == "advisory" for r in report["results"])
        assert api.get("/api/runs/" + original["run_id"]).json()["errors"] == 2


def test_recover_crash_without_replaying_agents_or_exports(monkeypatch):
    store = Store()
    job_store.init(store)
    spec = jobs.prepare(store, jobs.JobInput(dataset_id="demo", runner="demo-v2")).spec
    job_store.insert(store, "interrupted", spec)
    job_store.transition(store, "interrupted", "queued", "running")
    calls = []
    original = runner.Runner.predict

    def predict(self, case):
        calls.append(case.id)
        return original(self, case)

    monkeypatch.setattr(runner.Runner, "predict", predict)
    with client() as api:
        path = "/api/jobs/interrupted"
        assert api.get(path).json()["status"] == "interrupted"
        assert not calls
        assert api.post(path + "/resume").is_success
        job = until(api, path)
        assert len(calls) == job["total"]
    job_store.transition(store, job["id"], "completed", "finishing")
    with client() as api:
        assert api.get(path).json()["status"] == "completed"
        assert len(api.get("/api/runs").json()) == 1 and len(calls) == job["total"]


def test_failed_persistence_resumes_without_agent_calls(monkeypatch):
    with client() as api:
        store = app.state.store
        with monkeypatch.context() as patch:

            def failed(report):
                raise OSError("PRIVATE")

            patch.setattr(store, "save", failed)
            path = start(api)
            failed_job = until(api, path, "failed")
            assert "PRIVATE" not in str(failed_job) and failed_job["completed"] == 4
        monkeypatch.setattr(
            runner.Runner, "predict", lambda *args: pytest.fail("replay")
        )
        assert api.post(path + "/resume").is_success
        assert until(api, path)["completed"] == 4


def test_repetition_link_failure_rolls_back_before_executing():
    def stopped(sql, keys):
        assert len(keys) == 3
        assert sql("SELECT COUNT(*) FROM eval_jobs").fetchone()[0] == 3
        raise ValueError("failed to attach experiment")

    with client():
        store, engine = app.state.store, app.state.jobs
        plan = jobs.prepare(store, jobs.JobInput(dataset_id="demo", runner="demo-v2"))
        with pytest.raises(ValueError, match="failed to attach"):
            engine.enqueue_many(plan, 3, stopped)
        with store.session() as sql:
            assert sql("SELECT COUNT(*) FROM eval_jobs").fetchone()[0] == 0
        assert not engine.pending and not engine.stops
