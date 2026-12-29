import io
import json
from zipfile import ZipFile

import httpx
import pytest
from fastapi.testclient import TestClient

from agent_eval.api import app
from agent_eval.integrations import Ollama, Verdict


@pytest.fixture
def api():
    with TestClient(app, base_url="http://localhost") as client:
        yield client


def test_review_pack_separates_evidence_and_decisions(api, monkeypatch):
    def judge(self, case, prediction):
        if case.id == "hidden-2":
            raise httpx.DecodingError("missing")
        return Verdict(passed=True, reason="secret-reason")

    monkeypatch.setenv("OLLAMA_MODEL", "secret-model")
    monkeypatch.setattr(Ollama, "__call__", judge)
    cases = [
        {"id": f"hidden-{i}", "input": "Same question", "expected": 9007199254740993}
        for i in range(3)
    ]
    dataset = api.post("/api/datasets", json={"name": "Test", "cases": cases}).json()
    run = api.post(
        "/api/runs",
        json={
            "dataset_id": dataset["id"],
            "version": "secret-version",
            "judge": True,
            "predictions": [
                {"id": "hidden-0", "output": "</script><img src=x>"},
                {"id": "hidden-1", "error": "private-error"},
                {"id": "hidden-2", "output": "uncertain"},
            ],
        },
    ).json()
    path = "/api/runs/" + run["id"]
    assert api.patch(path + "/labels/hidden-0", json={"human_ok": False}).is_success
    response = api.post(path + "/blind-review", json={"guidance": "Check the number."})
    assert (
        response.status_code == 200 and response.headers["cache-control"] == "no-store"
    )
    with ZipFile(io.BytesIO(response.content)) as archive:
        assert set(archive.namelist()) == {"review.html", "organizer.json"}
        page = archive.read("review.html").decode()
        private = json.loads(archive.read("organizer.json"))
    for text in (
        "secret-",
        "hidden-",
        "private-error",
        "human_ok",
        "judge_ok",
        run["id"],
        "<img src=x>",
    ):
        assert text not in page
    assert "9007199254740993" in page
    deck = json.loads(page.split('id="deck">')[1].split("</script>")[0])
    assert deck["version"] == private["version"]
    assert deck["guidance"] == "Check the number."
    assert private["excluded"] == 1
    assert private["source"] == "secret-model"
    assert len({i["group"] for i in private["items"]}) == 1
    assert {i["case"]: i["checks"][0]["decision"] for i in private["items"]} == {
        "hidden-0": True,
        "hidden-2": None,
    }
    assert {c["key"] for c in deck["cards"]} == {i["key"] for i in private["items"]}
    assert "uncertain" not in str(private)
    with ZipFile(
        io.BytesIO(api.post(path + "/blind-review", json={}).content)
    ) as second:
        assert (
            json.loads(second.read("organizer.json"))["version"] != private["version"]
        )


def test_comparison_binds_instructions_cases_and_recordings(api, monkeypatch):
    def export(model="a", rule="Judge", expected=42, output=42, calls=None):
        monkeypatch.setenv("OLLAMA_MODEL", model)
        monkeypatch.setattr(
            Ollama,
            "__call__",
            lambda *args: Verdict(passed=model == "a", reason="decision"),
        )
        cases = [
            {"id": code, "input": "Question", "expected": expected}
            for code in ("xy" if model == "a" else "yx")
        ]
        dataset = api.post(
            "/api/datasets", json={"name": "Test", "cases": cases}
        ).json()
        run = api.post(
            "/api/runs",
            json={
                "dataset_id": dataset["id"],
                "version": "trial",
                "judge": True,
                "predictions": [
                    {"id": code, "output": output, "calls": calls or []}
                    for code in "xy"
                ],
            },
        ).json()
        response = api.post(
            f"/api/runs/{run['id']}/blind-review", json={"guidance": rule}
        )
        with ZipFile(io.BytesIO(response.content)) as archive:
            return json.loads(archive.read("organizer.json"))

    a, b = export(), export(model="b", rule=" Judge ")
    assert a["version"] != b["version"]
    assert b["judgeInfo"]["run"] == b["run"] != a["run"]
    assert b["judgeInfo"]["model"] == "b"
    assert a["items"][0]["checks"][0]["decision"] is True
    assert b["items"][0]["checks"][0]["decision"] is False
    assert a["assignment"] == b["assignment"]
    for changed in (
        export(rule="New instructions"),
        export(expected="42"),
        export(output="42"),
        export(calls=[{"name": "read", "arguments": {"index": 2}}]),
    ):
        assert changed["assignment"] != a["assignment"]


def test_no_judge_cannot_be_substituted_with_case_pass(api):
    run = api.post("/api/runs", json={"dataset_id": "demo", "version": "v2"}).json()
    assert (
        api.post("/api/runs/" + run["id"] + "/blind-review", json={}).status_code == 422
    )
    assert api.post("/api/runs/missing/blind-review", json={}).status_code == 404
    assert (
        api.post(
            "/api/runs/missing/blind-review", json={"guidance": "a" * 1001}
        ).status_code
        == 422
    )
