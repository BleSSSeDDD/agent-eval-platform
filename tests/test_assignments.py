import json
import os
import secrets
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from agent_eval.api import app

BASE = "/api/assignments"
PEOPLE = {"reviewers": ["Ann", "Bob"], "arbiter": "Kim"}


def client():
    return TestClient(app, base_url="http://localhost")


def run(api, rule="exact", answer="9007199254740993 extra"):
    cases = [
        {"id": f"private-{i}", "input": i, "expected": 9007199254740993}
        for i in range(5)
    ]
    dataset = api.post("/api/datasets", json={"name": "Sample", "cases": cases}).json()
    evaluator = api.post(
        "/api/evaluators",
        json={
            "name": "secret-" + uuid4().hex,
            "config": {"kind": "offline", "rule": rule},
        },
    ).json()
    response = api.post(
        "/api/runs",
        json={
            "version": "private-version",
            "dataset_id": dataset["id"],
            "evaluator_id": evaluator["id"],
            "predictions": [{"id": f"private-{i}", "output": answer} for i in range(4)]
            + [{"id": "private-4", "error": "private-error"}],
        },
    )
    response.raise_for_status()
    return response.json()["id"]


def create(api, run_id):
    response = api.post(
        BASE, json={**PEOPLE, "run_id": run_id, "guidance": " Check the number. "}
    )
    assert response.status_code == 201, response.text
    data = response.json()
    assert data["total"] == 4 and data["excluded"] == 1
    assert data["guidance"] == "Check the number."
    return BASE + "/" + data["id"]


def test_local_blind_votes_disputes_and_organizer_data():
    with client() as api:
        original = run(api)
        path = create(api, original)
        validation = path + "/validation"
        report = "/api/runs/" + original
        api.patch(
            report + "/labels/private-1", json={"human_ok": True}
        ).raise_for_status()
        before = api.get(report).json()

        def queue(name):
            res = api.get(path + "/queue", params={"reviewer": name})
            res.raise_for_status()
            return res.json()

        def vote(name, code, value):
            return api.put(
                path + "/votes/" + code, json={"reviewer": name, "vote": value}
            )

        assert api.get(path + "/queue").status_code == 422
        assert api.get(path + "/queue?reviewer=Eve").status_code == 404
        assert api.get(validation).status_code == 409
        assert queue("Kim")["cards"] == []
        initial = queue("Ann")
        for secret in (
            "secret-",
            "private-",
            original,
            "Bob",
            "Kim",
            "judge",
            "human_ok",
        ):
            assert secret not in str(initial)
        cards = initial["cards"]
        keys = [c["key"] for c in cards]
        assert len(set(keys)) == 4
        assert all(
            set(c) == {"key", "input", "reference", "answer", "vote"} for c in cards
        )
        assert all(
            c["reference"] == "9007199254740993" and c["vote"] is None for c in cards
        )
        assert vote("Ann", keys[0], "maybe").status_code == 422
        assert vote("Kim", keys[0], "yes").status_code == 404
        for code, value in zip(keys, ("yes", "no", "yes", "unknown")):
            vote("Bob", code, value).raise_for_status()
        assert queue("Ann") == initial
        assert api.get(validation).status_code == 409
        for code, value in zip(keys, ("no", "yes", "yes", "no")):
            vote("Ann", code, value).raise_for_status()
        assert [c["key"] for c in queue("Kim")["cards"]] == keys[:2]
        assert vote("Kim", keys[2], "no").status_code == 404
        assert vote("Kim", keys[3], "yes").status_code == 404
        assert vote("Bob", keys[0], "no").status_code == 409
        assert api.get(validation).json()["third"] is None
        vote("Kim", keys[0], "yes").raise_for_status()
        vote("Kim", keys[1], "unknown").raise_for_status()
        assert queue("Kim")["done"] == 2
        item = api.get(BASE).json()["assignments"][0]
        assert (item["disputes"], item["resolved"]) == (2, 1)
        assert [(p["reviewer"], p["done"], p["total"]) for p in item["progress"]] == [
            ("Ann", 4, 4),
            ("Bob", 4, 4),
            ("Kim", 2, 2),
        ]
        result = api.get(validation).json()
        organizer = result["organizer"]
        assert original == organizer["run"]
        assert organizer["excluded"] == 1 and len(organizer["items"]) == 4
        assert {item["key"] for item in organizer["items"]} == set(keys)
        votes = [result[k] for k in ("first", "second", "third")]
        assert {ballot["version"] for ballot in votes} == {organizer["version"]}
        assert len({ballot["reviewer"] for ballot in votes}) == 3
        assert [b["answers"][keys[0]]["answer"] for b in votes] == ["no", "yes", "yes"]
        assert result["third"]["answers"] == {
            keys[0]: {"answer": "yes"},
            keys[1]: {"answer": "unknown"},
        }
        assert api.get(report).json() == before
        assert api.get("/api/review/" + original).json()["counts"]["reviewed"] == 0

        other = run(api, rule="contains")
        judges = path + "/judges/"
        alternate = api.get(judges + other).json()
        assert (
            alternate["run"] == other and alternate["version"] != organizer["version"]
        )
        assert alternate["assignment"] == organizer["assignment"]
        assert all(i["checks"][0]["decision"] is False for i in organizer["items"])
        assert all(i["checks"][0]["decision"] is True for i in alternate["items"])
        assert api.get(judges + run(api, answer="changed")).status_code == 409
        assert api.get(judges + "missing").status_code == 404
        assert api.get(validation).json() == result


def test_requires_three_distinct_people_and_a_judged_run():
    with client() as api:
        plain = api.post(
            "/api/runs", json={"dataset_id": "demo", "version": "v1"}
        ).json()
        assert api.post(BASE, json={**PEOPLE, "run_id": plain["id"]}).status_code == 422
        body = {**PEOPLE, "run_id": run(api)}
        for fields in (
            {"reviewers": ["Ann"]},
            {"reviewers": ["Ann", " Ann "]},
            {"arbiter": " bob "},
            {"arbiter": " "},
            {"guidance": "x" * 1001},
            {"guidance": "\x00"},
        ):
            assert api.post(BASE, json={**body, **fields}).status_code == 422
        assert not api.get(BASE).json()["assignments"]


@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
def test_racing_votes_project_isolation_and_restart(backend, monkeypatch):
    if backend == "postgres":
        if not os.getenv("TEST_POSTGRES_URL"):
            pytest.skip("set TEST_POSTGRES_URL to a disposable database")
        monkeypatch.setenv("DATABASE_URL", os.environ["TEST_POSTGRES_URL"])
    with client() as api:
        project = api.post("/api/workspace/projects", json={"name": uuid4().hex}).json()
        api.headers["X-Eval-Project"] = project["id"]
        path = create(api, run(api))
        queue = path + "/queue?reviewer=Ann"
        card = api.get(queue).json()["cards"][0]["key"]
        url = path + "/votes/" + card
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(
                pool.map(
                    lambda v: api.put(url, json={"reviewer": "Ann", "vote": v}),
                    ["yes", "no"],
                )
            )
        assert sorted(r.status_code for r in results) == [200, 409]
        winner = next(r.json()["vote"] for r in results if r.is_success)
        opposite = "no" if winner == "yes" else "yes"
        api.put(url, json={"reviewer": "Bob", "vote": opposite}).raise_for_status()
        assert api.get(path + "/queue?reviewer=Kim").json()["total"] == 1
        api.put(url, json={"reviewer": "Kim", "vote": winner}).raise_for_status()
        del api.headers["X-Eval-Project"]
        assert api.get(queue).status_code == 404
        assert api.get(path + "/validation").status_code == 404
        assert api.put(url, json={"reviewer": "Bob", "vote": "no"}).status_code == 404
    with client() as reopened:
        reopened.headers["X-Eval-Project"] = project["id"]
        assert reopened.get(queue).json()["cards"][0]["vote"] == winner
        saved = reopened.get(BASE).json()["assignments"][0]
        assert saved["resolved"] == saved["disputes"] == 1
        assert [p["done"] for p in saved["progress"]] == [1, 1, 1]
        validation = reopened.get(path + "/validation").json()
        assert validation["third"]["answers"] == {card: {"answer": winner}}


def test_team_authorization_blinding_and_revocation(tmp_path, monkeypatch):
    with client() as local:
        run_id = run(local)
        local_path = create(local, run_id)
    accounts = tmp_path / "members.json"
    roles = {
        "Ann": "reviewer",
        "Bob": "reviewer",
        "Kim": "reviewer",
        "Eve": "reviewer",
        "Ed": "editor",
        "Vic": "viewer",
    }
    tokens = {name: secrets.token_urlsafe(32) for name in ("owner", *roles)}
    accounts.write_text(
        json.dumps({"owner": "owner", "users": tokens}), encoding="utf-8"
    )
    monkeypatch.setenv("EVAL_USERS_FILE", str(accounts))
    with client() as api:

        def login(name):
            api.post(
                "/api/workspace/login", json={"user": name, "token": tokens[name]}
            ).raise_for_status()

        members = "/api/workspace/members/"
        login("owner")
        for name, role in roles.items():
            api.put(members + name, json={"role": role}).raise_for_status()
        owner_cookie = api.cookies.get("eval_session")
        api.cookies.clear()  # Keep a separate admin session to revoke a live reviewer.
        login("Ed")
        assert api.get(BASE).json() == {
            "team": True,
            "candidates": ["Ann", "Bob", "Eve", "Kim"],
            "assignments": [],
        }
        assert api.get(local_path + "/validation").status_code == 404
        for invalid in ("Ed", "Vic", "owner", "unknown"):
            body = {**PEOPLE, "run_id": run_id, "arbiter": invalid}
            assert api.post(BASE, json=body).status_code == 422
        path = create(api, run_id)
        queue = path + "/queue"
        validation = path + "/validation"
        alternate = path + "/judges/" + run_id
        assert api.get(queue + "?reviewer=Ann").status_code == 403
        assert api.get(alternate).status_code == 200
        login("Eve")
        assert not api.get(BASE).json()["assignments"]
        assert api.get(queue).status_code == 404
        login("Ann")
        listing = api.get(BASE).json()
        assert not listing["candidates"]
        assignment = listing["assignments"][0]
        assert set(assignment) == {"id", "guidance", "created_at", "mine", "total"}
        assert assignment["mine"] == {
            "role": "reviewer",
            "reviewer": "Ann",
            "done": 0,
            "total": 4,
        }
        assert api.get(local_path + "/queue").status_code == 404
        assert api.get(queue + "?reviewer=Bob").status_code == 403
        card = api.get(queue).json()["cards"][0]["key"]
        url = path + "/votes/" + card
        assert api.put(url, json={"reviewer": "Bob", "vote": "yes"}).status_code == 403
        api.put(url, json={"vote": "yes"}).raise_for_status()
        login("Bob")
        assert api.get(queue).json()["cards"][0]["vote"] is None
        assert api.get("/api/workspace/activity?limit=1").status_code == 403
        api.put(url, json={"vote": "no"}).raise_for_status()
        login("Kim")
        assert api.get(queue).json()["total"] == 1
        assert api.get(validation).status_code == api.get(alternate).status_code == 403
        owner = {"Cookie": "eval_session=" + owner_cookie}
        assert api.get(validation, headers=owner).status_code == 200
        api.put(
            members + "Kim", json={"role": "viewer"}, headers=owner
        ).raise_for_status()
        assert api.get(BASE).status_code == api.get(queue).status_code == 403
        assert api.put(url, json={"vote": "yes"}).status_code == 403
        api.delete(members + "Kim", headers=owner).raise_for_status()
        assert api.get(queue).status_code == 403
    monkeypatch.delenv("EVAL_USERS_FILE")
    with client() as local:
        assert local.get(queue + "?reviewer=Ann").status_code == 404
        assert local.get(validation).status_code == 404
        assert local.get(local_path + "/queue?reviewer=Ann").status_code == 200
