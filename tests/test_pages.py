import sqlite3

import pytest
from fastapi.testclient import TestClient

from agent_eval.api import app
from agent_eval.store import Store


@pytest.fixture
def client():
    with TestClient(app, base_url="http://localhost") as api:
        yield api


def test_windowed_comparison_and_labels(client, monkeypatch):
    cases = [{"id": f"case_{i}", "input": "q", "expected": "ok"} for i in range(120)]
    dataset = client.post("/api/datasets", json={"name": "Test", "cases": cases}).json()
    path = "/api/datasets/" + dataset["id"] + "/export"
    assert len(client.get(path).json()) == len(cases)

    def launch(version, wrong, baseline=None):
        predictions = [
            {"id": c["id"], "output": "no" if i == wrong else "ok"}
            for i, c in enumerate(cases)
        ]
        res = client.post(
            "/api/runs",
            json={
                "dataset_id": dataset["id"],
                "version": version,
                "predictions": predictions,
                "baseline_id": baseline,
            },
        )
        res.raise_for_status()
        return res.json()

    original = launch("a", 0)
    current = launch("b", 106, original["id"])
    path = "/api/runs/" + current["id"]
    # No deserializing of a full run in the interactive review path.
    monkeypatch.setattr(Store, "report", lambda *args: pytest.fail("unbounded read"))
    page = client.get(path + "/page?limit=10&focus=case_106").json()
    assert page["offset"] == 100 and page["matched"] == 120
    assert len(page["previous"]) == len(page["report"]["results"]) == 10
    assert page["comparison"]["regressions"] == ["case_106"]
    assert page["comparison"]["improvements"] == ["case_0"]
    assert client.get(path + "/page?limit=201").status_code == 422
    assert client.get(path + "/page?filter=Regression").json()["matched"] == 1
    assert client.get(path + "/page?q=%25").json()["matched"] == 0
    assert client.get(path + "/page?baseline_id=").json()["comparison"] is None
    changed = client.patch(path + "/labels/case_106", json={"human_ok": False})
    assert changed.json()["labelled"] == 1 and len(changed.content) < 500
    assert client.get(path + "/page?filter=Unlabelled").json()["matched"] == 119
    assert (
        client.get(path + "/page?q=case_106").json()["report"]["results"][0]["human_ok"]
        is False
    )
    assert (
        client.patch(path + "/labels/case_106", json={"human_ok": None}).json()[
            "labelled"
        ]
        == 0
    )


def test_upgrade_prior_db_in_place(client):
    run = client.post("/api/runs", json={"dataset_id": "demo", "version": "v2"}).json()
    case = run["results"][0]["case"]["id"]
    key = run["id"]
    path = "/api/runs/" + key
    client.put(path + "/labels/" + case, json={"human_ok": True}).raise_for_status()
    # Simulate the pre-index database with only original tables.
    with sqlite3.connect(app.state.store.path) as db:
        for name in ("eval_headers", "eval_results", "eval_catalog"):
            db.execute("DROP TABLE " + name)
    app.state.store = Store()
    page = client.get(path + "/page").json()
    assert page["labelled"] == 1
    assert page["report"]["results"][0]["human_ok"] is True
    assert client.get(path + "/page").json() == page
