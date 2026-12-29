import json
import os

import httpx
import pytest
from fastapi.testclient import TestClient

from agent_eval.__main__ import main
from agent_eval.api import app
from agent_eval.integrations import Ollama, Verdict
from agent_eval.store import ROOT


def client():
    return TestClient(app, base_url="http://127.0.0.1")


def test_runs_history_and_export():
    with client() as api:
        assert api.get("/openapi.json").is_success
        assert api.get("/docs").is_success
        assert api.get("/api/config").json()["judge_model"] is None
        assert api.get("/api/config", headers={"Host": "other.example"}).status_code == 400
        previous = api.post("/api/runs", json={"dataset_id": "demo", "version": "v1"}).json()
        current = api.post(
            "/api/runs", json={"dataset_id": "demo", "version": "v2", "baseline_id": previous["id"]}
        ).json()
        path = "/api/runs/" + current["id"]

    with client() as api:
        assert len(api.get("/api/runs").json()) == 2
        diff = api.get(path + "/compare/" + previous["id"]).json()
        assert diff["improvements"] == ["by-city", "no-match"]
        response = api.get(path + "/export")
        assert "attachment" in response.headers["Content-Disposition"]
        assert response.json() == current


@pytest.fixture(params=["sqlite", "postgres"])
def database(monkeypatch, request):
    if request.param == "postgres":
        if not os.getenv("TEST_POSTGRES_URL"):
            pytest.skip("set TEST_POSTGRES_URL to a disposable database")
        monkeypatch.setenv("DATABASE_URL", os.environ["TEST_POSTGRES_URL"])


def test_cli_and_api_share_dataset_identity(tmp_path, database):
    cases = [{"id": key, "input": {"a": 0, "b": False}, "expected": 1} for key in ("x", "y")]
    source = tmp_path / "custom.json"
    outputs = tmp_path / "outputs.json"
    source.write_text(json.dumps(cases), encoding="utf-8")
    outputs.write_text('[{"id":"x","output":1},{"id":"y","output":1}]', encoding="utf-8")
    args = ["run", "--dataset", str(source), "--predictions", str(outputs), "--save"]
    runs = []
    for version in ("v1", "v2"):
        report = tmp_path / f"{version}.json"
        assert main([*args, "--version", version, "--report", str(report)]) == 0
        runs.append(json.loads(report.read_text(encoding="utf-8")))
    first, second = runs
    assert first["id"] != second["id"] and first["dataset_id"] == second["dataset_id"]

    with client() as api:

        def upload(rows):
            return api.post("/api/datasets", json={"name": "copy", "cases": rows}).json()

        cases[0]["input"] = {"b": False, "a": 0}
        same = upload(cases[::-1])
        assert same == {"id": first["dataset_id"], "name": "custom", "count": 2}
        assert api.get("/api/datasets").json().count(same) == 1
        diff = api.get(f"/api/runs/{second['id']}/compare/{first['id']}")
        assert diff.json() == {"improvements": [], "regressions": []}
        cases[0]["expected"] = True
        assert upload(cases)["id"] != same["id"]
        for key in ("demo", "internhub"):
            original = json.loads((ROOT / "data" / f"{key}.json").read_text(encoding="utf-8"))
            assert upload(original[::-1])["id"] == key
        source.write_bytes((ROOT / "data/demo.json").read_bytes())
        assert main(["run", "--dataset", str(source), "--save"]) == 0
        assert api.get("/api/runs").json()[0]["dataset_id"] == "demo"


def test_import_and_calibration_survive_restart(monkeypatch, database):
    monkeypatch.setenv("OLLAMA_MODEL", "test")
    monkeypatch.setattr(
        Ollama,
        "__call__",
        lambda self, case, prediction: Verdict(passed=prediction.output, reason="test verdict"),
    )
    cases = [
        {"id": key, "input": "prompt", "expected": "answer", "match": "judge"}
        for key in ("tp", "fp", "tn", "fn")
    ]
    with client() as api:
        data = api.post("/api/datasets", json={"name": "grades", "cases": cases}).json()
        run = api.post(
            "/api/runs",
            json={
                "version": "test",
                "dataset_id": data["id"],
                "judge": True,
                "predictions": [{"id": c["id"], "output": c["id"].endswith("p")} for c in cases],
            },
        ).json()
        assert run["passed"] == 2 and run["calibration"]["recall"] is None
        path = "/api/runs/" + run["id"]
        for key in ("tp", "fp", "tn", "fn"):
            assert api.put(
                f"{path}/labels/{key}", json={"human_ok": key in ("tp", "fn")}
            ).is_success

    with client() as api:
        assert data in api.get("/api/datasets").json()
        assert api.get("/api/datasets/" + data["id"]).json()["cases"][0]["id"] == "tp"
        scores = api.get(path).json()["calibration"]
        assert scores == {
            "tp": 1,
            "tn": 1,
            "fp": 1,
            "fn": 1,
            "precision": 0.5,
            "recall": 0.5,
            "f1": 0.5,
            "tpr": 0.5,
            "tnr": 0.5,
        }
        for selection, expected in (("False pass", "fp"), ("False fail", "fn")):
            page = api.get(path + "/page", params={"filter": selection}).json()
            assert page["report"]["calibration"] == scores
            assert [r["case"]["id"] for r in page["report"]["results"]] == [expected]
        assert api.get(path + "/export").json()["calibration"] == scores
        updated = api.put(f"{path}/labels/fp", json={"human_ok": None}).json()
        assert updated["calibration"]["precision"] == 1
        assert updated["calibration"]["tnr"] == 1
        patch = api.patch(f"{path}/labels/tn", json={"human_ok": None}).json()
        assert patch["calibration"]["tnr"] is None
        assert patch["calibration"]["tpr"] == 0.5
        assert api.put(f"{path}/labels/unknown", json={"human_ok": True}).status_code == 404


def test_invalid_input_and_judge_failure(monkeypatch):
    with client() as api:
        item = {"id": "a", "input": "x", "expected": "a"}
        for cases in ([], [item, item], [{**item, "match": "vacancies"}]):
            assert (
                api.post("/api/datasets", json={"name": "test", "cases": cases}).status_code == 422
            )
        base = {"dataset_id": "demo", "version": "v2"}
        assert api.post("/api/runs", json={**base, "dataset_id": "missing"}).status_code == 404
        for extra in ({"min_pass": 1.1}, {"judge": True}, {"url": "bad"}, {"predictions": []}):
            assert api.post("/api/runs", json={**base, **extra}).status_code == 422
        monkeypatch.setenv("OLLAMA_MODEL", "test")
        monkeypatch.setattr(
            httpx,
            "post",
            lambda *a, **k: httpx.Response(
                200, json={"done": False}, request=httpx.Request("POST", "http://localhost")
            ),
        )
        response = api.post("/api/runs", json={**base, "judge": True})
        assert response.status_code == 201
        report = response.json()
        assert report["errors"] == report["total"] == report["passed"]
        assert not report["gate_passed"]
        assert all(r["output_ok"] and r["calls_ok"] for r in report["results"])
        assert all("DecodingError" in r["judge_error"] for r in report["results"])
        assert api.get("/api/runs/" + report["id"]).json() == report


def test_partial_judge_outage_and_runtime_labels(monkeypatch, database):
    def judge(self, case, prediction):
        if case.id == "timeout":
            raise httpx.ReadTimeout("timeout")
        if case.id == "unavailable":
            httpx.Response(
                503, request=httpx.Request("POST", "http://localhost")
            ).raise_for_status()
        return Verdict(passed=True, reason="matches")

    monkeypatch.setenv("OLLAMA_MODEL", "test")
    monkeypatch.setattr(Ollama, "__call__", judge)
    cases = [
        {"id": key, "input": "prompt", "expected": "answer", "match": "judge"}
        for key in ("first", "timeout", "runtime", "unavailable", "last")
    ]
    predictions = [{"id": item["id"], "output": "answer"} for item in cases]
    predictions[2] = {"id": "runtime", "error": "failed prediction"}
    with client() as api:
        dataset = api.post("/api/datasets", json={"name": "mixed", "cases": cases}).json()
        payload = {
            "version": "test",
            "dataset_id": dataset["id"],
            "judge": True,
            "predictions": predictions,
            "min_pass": 0,
        }
        report = api.post("/api/runs", json=payload).json()
        assert not report["gate_passed"] and report["errors"] == 3 and report["passed"] == 2
        first, timed, runtime, unavailable, last = report["results"]
        assert first["passed"] and last["passed"]
        assert "ReadTimeout" in timed["judge_error"] and timed["error"] is None
        assert not timed["passed"] and timed["judge_ok"] is None
        assert "503" in unavailable["judge_error"]
        assert runtime["error"] == "failed prediction" and runtime["judge_error"] is None
        path = "/api/runs/" + report["id"]
        assert api.get(path).json() == report
        assert api.put(path + "/labels/runtime", json={"human_ok": False}).status_code == 422
        graded = api.put(path + "/labels/timeout", json={"human_ok": False}).json()
        assert graded["results"][1]["human_ok"] is False
        assert graded["calibration"]["fp"] == graded["calibration"]["tn"] == 0


@pytest.mark.parametrize("field", ["latency_ms", "cost_usd"])
def test_out_of_range_measurements_are_rejected(field):
    with client() as api:
        predictions = [
            {"id": row["id"], "output": None, field: 1e308}
            for row in api.get("/api/datasets/demo").json()["cases"]
        ]
        payload = {"dataset_id": "demo", "version": "large", "predictions": predictions}
        assert api.post("/api/runs", json=payload).status_code == 422
        assert api.get("/api/runs").json() == []
