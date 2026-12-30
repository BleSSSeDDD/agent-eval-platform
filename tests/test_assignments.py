import json
import os
import secrets
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from agent_eval import assignments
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


def test_annotation_revisions_and_legacy_ballots_survive_restart():
    with client() as api:
        path = create(api, run(api))
        validation = path + "/validation"
        cards = api.get(path + "/queue?reviewer=Ann").json()["cards"]

        def cast(person, index, value):
            return api.put(
                path + "/votes/" + cards[index]["key"],
                json={"reviewer": person, "vote": value},
            )

        first = api.get(BASE).json()["assignments"][0]
        assert first["revision"] == 0 and first["status"] == "draft"
        cast("Ann", 0, "yes").raise_for_status()
        with app.state.store.session() as sql, pytest.raises(HTTPException) as error:
            assignments.annotation_state(sql, first["id"], 0)
        assert error.value.status_code == 412
        cast("Bob", 0, "no").raise_for_status()
        before = api.get(validation).json()
        assert before["revisions"] == [2]
        assert before["revision"] == 2 and before["status"] == "draft"
        assert cast("Bob", 0, "yes").status_code == 409
        cast("Kim", 0, "yes").raise_for_status()
        for i in range(1, 4):
            cast("Ann", i, "unknown").raise_for_status()
            cast("Bob", i, "yes").raise_for_status()
        current = api.get(validation).json()
        assert current["revisions"] == list(range(2, 10))
        assert current["revision"] == current["latest"] == 9
        assert current["updated"] >= before["updated"]
        assert current["status"] == "final"
        with app.state.store.session() as sql:
            assert assignments.annotation_state(sql, first["id"], 0) == {
                name: current[name] for name in ("revision", "status", "updated")
            }
        assert api.get(validation + "?revision=-1").status_code == 422
        assert api.get(validation + "?revision=1").status_code == 409
        assert api.get(validation + "?revision=10").status_code == 404
        old = api.get(validation + "?revision=2").json()
        assert old == {**before, "latest": 9, "revisions": current["revisions"]}
        assert api.get(BASE).json()["assignments"][0]["status"] == "final"

        # Simulate the original schema. Votes have authors but no sequence or time.
        with app.state.store.session() as sql:
            sql("DROP TABLE eval_assignment_events")
    for _ in range(2):
        with client() as api:
            migrated = api.get(validation + "?revision=0").json()
            assert migrated == {
                **current,
                "revision": 0,
                "latest": 0,
                "revisions": [0],
                "updated": None,
            }
            assert api.get(path + "/queue?reviewer=Ann").json()["done"] == 4


@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
def test_team_replacement_preserves_authorship_and_independence(
    backend, tmp_path, monkeypatch
):
    if backend == "postgres":
        if not os.getenv("TEST_POSTGRES_URL"):
            pytest.skip("set TEST_POSTGRES_URL to a disposable database")
        monkeypatch.setenv("DATABASE_URL", os.environ["TEST_POSTGRES_URL"])
    accounts = tmp_path / "members.json"
    users = ["owner", "Ann", "Bob", "Kim", "Eve", "Tim", "Sue", "Ed", "Vic"]
    tokens = {name: secrets.token_urlsafe(32) for name in users}

    def configure(exclude=None):
        active = {k: v for k, v in tokens.items() if k != exclude}
        accounts.write_text(json.dumps({"owner": "owner", "users": active}))

    def login(user):
        api.post(
            "/api/workspace/login", json={"user": user, "token": tokens[user]}
        ).raise_for_status()

    def role(name, value="reviewer"):
        api.put(members + name, json={"role": value}).raise_for_status()

    def assignment():
        return api.get(BASE).json()["assignments"][0]

    def replace(name, candidate):
        return api.put(
            path + "/replace", json={"reviewer": name, "replacement": candidate}
        )

    def cast(index, value):
        return api.put(path + "/votes/" + keys[index], json={"vote": value})

    configure()
    monkeypatch.setenv("EVAL_USERS_FILE", str(accounts))
    members = "/api/workspace/members/"
    with client() as api:
        login("owner")
        project = api.post("/api/workspace/projects", json={"name": uuid4().hex}).json()
        api.headers["X-Eval-Project"] = project["id"]
        for user in users[1:-2]:
            role(user)
        role("Ed", "editor")
        role("Vic", "viewer")
        original = run(api)
        path = create(api, original)
        queue = path + "/queue"
        validation = path + "/validation"
        login("Ann")
        keys = [c["key"] for c in api.get(queue).json()["cards"]]
        cast(0, "no").raise_for_status()
        login("owner")
        role("Ann", "viewer")
        login("Ann")
        assert api.get("/api/runs/" + original).status_code == 200
        login("owner")
        role("Ann")
        role("Vic")
        api.delete(members + "Bob").raise_for_status()
        role("Bob")
        configure("Kim")
        assert all(not p["available"] for p in assignment()["progress"])
        configure()
    with client() as api:
        api.headers["X-Eval-Project"] = project["id"]
        for user in ("Ann", "Bob", "Kim"):
            login(user)
            assert not api.get(BASE).json()["assignments"]
            assert api.get(queue).status_code == 404
            assert cast(1, "yes").status_code == 404
        login("Ed")
        item = assignment()
        assert all(p["replaceable"] for p in item["progress"])
        assert "Vic" in item["blocked_reviewers"]
        for invalid in ("Ann", "Kim", "Ed", "Vic", "owner", "missing"):
            assert replace("Ann", invalid).status_code == 422
        first = replace("Ann", "Eve").json()
        assert first["revision"] == 2
        assert first["previous_reviewers"] == ["Ann"]
        assert first["progress"][0]["previous"][0]["done"] == 1
        assert replace("Bob", "Ann").status_code == 422
        assert replace("Bob", "Eve").status_code == 422
        assert replace("Eve", "Sue").status_code == 409
        replace("Bob", "Tim").raise_for_status()
        replace("Kim", "Sue").raise_for_status()
        login("Eve")
        personal = assignment()
        assert set(personal) == {"id", "guidance", "created_at", "mine", "total"}
        assert personal["total"] == personal["mine"]["total"] == 3
        assert personal["mine"]["done"] == 0
        remaining = api.get(queue).json()["cards"]
        assert [c["key"] for c in remaining] == keys[1:]
        assert all(c["vote"] is None for c in remaining)
        assert cast(0, "yes").status_code == 404
        for i in range(1, 4):
            cast(i, "yes").raise_for_status()
        login("Tim")
        for i, value in enumerate(("yes", "no", "yes", "yes")):
            cast(i, value).raise_for_status()
        login("Sue")
        cast(0, "yes").raise_for_status()
        cast(1, "unknown").raise_for_status()
        login("owner")
        previous = api.get(validation).json()
        assert previous["first"]["answers"][keys[0]] == {"answer": "no"}
        assert previous["status"] == "draft"
        assert assignment()["progress"][2]["replaceable"]
        tokens["Joy"] = secrets.token_urlsafe(32)
        configure()
        role("Joy")
        result = replace("Sue", "Joy").json()
        assert result["revision"] == previous["revision"] + 1
        assert result["progress"][2]["previous"][-1] == {
            "reviewer": "Sue",
            "done": 2,
            "reopened": 1,
        }
        login("Joy")
        assert assignment()["mine"]["total"] == 1
        assert assignment()["mine"]["done"] == 0
        pending = api.get(queue).json()["cards"]
        assert len(pending) == 1 and pending[0]["key"] == keys[1]
        assert pending[0]["vote"] is None
        assert cast(0, "no").status_code == 404
        cast(1, "unknown").raise_for_status()
        login("owner")
        # A previous arbiter remains ineligible even without a membership change.
        assert replace("Joy", "Sue").status_code == 422
        tokens["Pat"] = secrets.token_urlsafe(32)
        configure()
        role("Pat")
        replace("Joy", "Pat").raise_for_status()
        login("Pat")
        assert assignment()["mine"] == {
            "role": "arbiter",
            "reviewer": "Pat",
            "done": 0,
            "total": 1,
        }
        assert api.get(queue).json()["cards"] == pending
        cast(1, "no").raise_for_status()
        login("Ed")
        latest = api.get(validation).json()
        assert latest["status"] == "final"
        assert latest["third"]["answers"] == {
            keys[0]: {"answer": "yes"},
            keys[1]: {"answer": "no"},
        }
        older = api.get(validation, params={"revision": previous["revision"]}).json()
        assert older["third"] == previous["third"]
        assert older["updated"] == previous["updated"]
        assert older["status"] == "draft"
