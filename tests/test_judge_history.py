import json
import os
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from secrets import token_urlsafe
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from agent_eval.api import app
from agent_eval.store import Store

URL = "/api/judge-history"


def client():
    return TestClient(app, base_url="http://localhost")


def summary(candidate="b"):
    def rate(hit):
        return {
            "correct": hit,
            "n": 1,
            "rate": hit,
            "groups": 1,
            "interval": [0.20654931437723745, 1] if hit else [0, 0.7934506856227626],
            "method": "Wilson",
        }

    def side(run, positive):
        return {
            "info": {"run": run, "model": "test", "source": "fixture", "version": "v1"},
            "coverage": {"scored": 2, "total": 2, "rate": 1},
            "missing": 0,
            "tp": positive,
            "tn": 1 - positive,
            "fp": positive,
            "fn": 1 - positive,
            "tpr": rate(positive),
            "tnr": rate(1 - positive),
        }

    def delta(change):
        return {
            "n": 1,
            "groups": 1,
            "delta": change,
            "interval": None,
            "method": None,
            "reason": "one group",
            "smallSample": True,
        }

    return {
        "cohort": sha256(b"same votes").hexdigest(),
        "title": "Trial",
        "phase": "audit",
        "reviewers": 2,
        "sample": "run",
        "track": "demo",
        "metric": "answer",
        "total": 2,
        "paired": 2,
        "base": side("a", 0),
        "candidate": side(candidate, 1),
        "counts": {
            "fixed": 1,
            "regressed": 1,
            "unchanged": 0,
            "unscored": 0,
            "unresolved": 0,
        },
        "deltas": {"tpr": delta(1), "tnr": delta(-1)},
        "coverageDropped": False,
    }


@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
def test_project_history_concurrency_pagination_and_restart(backend, monkeypatch):
    if backend == "postgres":
        if not os.getenv("TEST_POSTGRES_URL"):
            pytest.skip("set TEST_POSTGRES_URL to a disposable database")
        monkeypatch.setenv("DATABASE_URL", os.environ["TEST_POSTGRES_URL"])
    monkeypatch.setattr("agent_eval.judge_history.time_ns", lambda: 1700000000000000000)
    with client() as api:
        project = api.post("/api/workspace/projects", json={"name": uuid4().hex}).json()
        api.headers["X-Eval-Project"] = project["id"]
        with ThreadPoolExecutor(max_workers=2) as pool:
            codes = pool.map(
                lambda _: api.post(URL, json=summary()).status_code, range(2)
            )
        assert sorted(codes) == [201, 409]
        assert api.post(URL, json=summary("c")).status_code == 201
        page = api.get(URL, params={"limit": 1}).json()
        (first,) = page["items"]
        assert page["more"] and first["author"] == "local"
        assert first["status"] == "final"
        assert api.get(URL + "/" + first["id"]).json() == first
        assert api.get(URL, params={"before": first["saved"]}).status_code == 422
        del api.headers["X-Eval-Project"]
        assert api.get(URL).json() == {"items": [], "more": False}
        assert api.get(URL + "/" + first["id"]).status_code == 404
        assert api.delete(URL + "/" + first["id"]).status_code == 404
    with client() as reopened:
        reopened.headers["X-Eval-Project"] = project["id"]
        query = {"before": first["saved"], "cursor": first["id"], "limit": 1}
        page = reopened.get(URL, params=query).json()
        (last,) = page["items"]
        assert not page["more"] and first["id"] > last["id"]
        assert {s["candidate"]["info"]["run"] for s in (first, last)} == {"b", "c"}
        assert reopened.delete(URL + "/" + last["id"]).status_code == 204
        assert reopened.get(URL + "/" + last["id"]).status_code == 404
        assert reopened.get(URL).json()["items"] == [first]


def test_only_consistent_summaries_and_no_raw_fields():
    with client() as api:
        for extra in (
            {"rows": []},
            {"author": "owner"},
            {"saved": 1},
            {"project": "other"},
            {"paired": 1},
            {"coverageDropped": True},
            {"reviewers": True},
        ):
            assert api.post(URL, json={**summary(), **extra}).status_code == 422
        for path, value in (
            ("base.info.prompt", "hidden"),
            ("candidate.info.run", "a"),
            ("base.coverage.scored", 0),
            ("candidate.tpr.rate", 0),
            ("base.tnr.n", 0),
            ("deltas.tpr.delta", -1),
            ("counts.regressed", 0),
            ("candidate.tnr.interval", [1, 0]),
            ("base.tpr.interval", [0.99, 1]),
            ("base.tpr.method", "cluster bootstrap"),
            ("deltas.tpr.reason", "no pairs"),
        ):
            payload = summary()
            *keys, field = path.split(".")
            parent = payload
            for key in keys:
                parent = parent[key]
            parent[field] = value
            assert api.post(URL, json=payload).status_code == 422
        assert not api.get(URL).json()["items"]


def test_changes_must_be_feasible_in_each_human_class():
    with client() as api:
        # One positive fixed and one negative lost. The net score stayed flat.
        item = summary()
        item["counts"].update(fixed=0, regressed=0, unchanged=2)
        assert api.post(URL, json=item).status_code == 422
        assert api.post(URL, json=summary()).status_code == 201


def test_paired_bounds_must_follow_observed_transitions():
    def rate(hits):
        bounds = [[0, 0.6576197724933469], [0.09453120573423074, 0.9054687942657693]]
        return {
            "correct": hits,
            "rate": hits / 2,
            "interval": bounds[hits],
            "groups": 2,
            "n": 2,
            "method": "Wilson",
        }

    def change(delta, interval):
        return {
            "n": 2,
            "groups": 2,
            "smallSample": True,
            "delta": delta,
            "interval": interval,
            "method": "paired cluster bootstrap" if interval else None,
            "reason": None if interval else "no spread",
        }

    payload = summary()
    payload.update(total=4, paired=4)
    for side in (payload["base"], payload["candidate"]):
        side.update(
            tp=1,
            tn=1,
            fp=1,
            fn=1,
            tpr=rate(1),
            tnr=rate(1),
            coverage={"scored": 4, "total": 4, "rate": 1},
        )
    payload["counts"].update(fixed=0, regressed=0, unchanged=4)
    payload["deltas"].update(tpr=change(0, [-1, 1]), tnr=change(0, None))
    with client() as api:
        assert api.post(URL, json=payload).status_code == 422
        payload["base"].update(tp=0, fn=2, tpr=rate(0))
        payload["counts"].update(fixed=1, unchanged=3)
        for bounds in (None, [-0.99, -0.05], [0, 0.5]):
            payload["deltas"]["tpr"] = change(0.5, bounds)
            assert api.post(URL, json=payload).status_code == 422
        payload["deltas"]["tpr"] = change(0.5, [0, 1])
        assert api.post(URL, json=payload).status_code == 201


def test_old_history_upgrades_without_reusing_deleted_links():
    item = summary()
    identity = json.dumps([item["cohort"], "a", "b"], separators=(",", ":"))
    key = sha256(identity.encode()).hexdigest()
    with Store().session() as sql:
        sql(
            "CREATE TABLE eval_judge_history (team INTEGER, id TEXT, saved BIGINT, "
            "author TEXT, summary TEXT, PRIMARY KEY(team,id))"
        )
        sql(
            "INSERT INTO eval_judge_history VALUES (0,?,1,'local',?)",
            (key, json.dumps(item)),
        )
    with client() as api:
        path = URL + "/" + key
        assert api.get(path).json()["status"] == "legacy"
        assert api.post(URL, json=item).status_code == 409
        assert api.delete(path).status_code == 204
        assert api.post(URL, json=item).status_code == 201
        assert api.get(path).status_code == 404


def test_draft_pilot_incompatible_cohorts_and_old_records():
    with client() as api:
        item = {**summary(), "reviewers": 1}
        key = api.post(URL, json=item).json()["id"]
        record = api.get(URL + "/" + key).json()
        assert record["status"] == "draft" and record["reviewers"] == 1
        for change in (
            {"reviewers": 2},
            {"phase": "test"},
            {"track": "other"},
            {"sample": "random", "metric": "truthful"},
        ):
            payload = {**summary("c"), "reviewers": 1, **change}
            assert api.post(URL, json=payload).status_code == 422
        with app.state.store.session() as sql:
            sql(
                "UPDATE eval_judge_history SET summary=? WHERE id=?",
                (json.dumps(item), key),
            )
        assert api.get(URL + "/" + key).json()["status"] == "legacy"
        assert api.get(URL).json()["items"][0]["status"] == "legacy"
        with app.state.store.session() as sql:
            sql("DROP TABLE eval_judge_series")
    with client() as upgraded:
        assert upgraded.get(URL + "/" + key).json()["status"] == "legacy"
        assert upgraded.post(URL, json=summary("new")).status_code == 422
        compatible = {**summary("new"), "reviewers": 1}
        assert upgraded.post(URL, json=compatible).status_code == 201


def test_history_team_roles_and_local_separation(tmp_path, monkeypatch):
    with client() as api:
        assert api.post(URL, json=summary()).status_code == 201
    users = {u: token_urlsafe() for u in ("owner", "alex", "kim")}
    accounts = tmp_path / "members.json"
    accounts.write_text(json.dumps({"owner": "owner", "users": users}))
    monkeypatch.setenv("EVAL_USERS_FILE", str(accounts))

    with client() as api:

        def login(name):
            body = {"user": name, "token": users[name]}
            api.post("/api/workspace/login", json=body).raise_for_status()

        def role(name, value):
            api.put(
                "/api/workspace/members/" + name, json={"role": value}
            ).raise_for_status()

        login("owner")
        assert api.get(URL).json()["items"] == []
        role("alex", "editor")
        role("kim", "viewer")
        login("alex")
        saved = api.post(URL, json=summary()).json()
        path = URL + "/" + saved["id"]
        login("kim")
        assert api.get(URL).json()["items"][0]["author"] == "alex"
        assert api.get(path).json()["author"] == "alex"
        assert api.post(URL, json=summary("c")).status_code == 403
        assert api.delete(path).status_code == 403
        login("owner")
        role("kim", "editor")
        login("kim")
        assert api.delete(path).status_code == 404
        login("alex")
        assert api.delete(path).status_code == 204
        again = api.post(URL, json=summary())
        assert again.status_code == 201
        assert api.get(path).status_code == 404
        path = URL + "/" + again.json()["id"]
        login("owner")
        role("kim", "reviewer")
        login("kim")
        assert api.get(URL).status_code == api.delete(path).status_code == 403
        assert api.get(path).status_code == 403
        assert api.post(URL, json=summary("d")).status_code == 403
        login("owner")
        assert api.delete(path).status_code == 204
