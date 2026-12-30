import json
import os
import re
import secrets
from collections import Counter
from time import monotonic, sleep
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from agent_eval import job_store, workspace
from agent_eval.api import app
from agent_eval.store import Store

BASE = "/api/workspace"
LOGIN = BASE + "/login"
LOGOUT = BASE + "/logout"
MEMBERS = BASE + "/members"
PROJECTS = BASE + "/projects"
ACTIVITY = BASE + "/activity"
RUN = {"dataset_id": "demo", "version": "v1"}
JOB = {"dataset_id": "demo", "runner": "demo-v2"}
POLICY = {"name": "Minimum", "limits": {"min_pass": 0.8}}
DEFAULT = {"id": "default", "name": "Default", "role": "admin"}
TOKENS = {name: secrets.token_urlsafe(32) for name in ("owner", "alex", "kim")}


def client():
    return TestClient(app, base_url="http://localhost:8000")


def configure(path, **users):
    path.write_text(
        json.dumps({"owner": "owner", "users": users or TOKENS}), encoding="utf-8"
    )


@pytest.fixture
def team(monkeypatch, tmp_path):
    path = tmp_path / "members.json"
    configure(path)
    monkeypatch.setenv("EVAL_USERS_FILE", str(path))
    return path


def login(api, user="owner"):
    response = api.post(LOGIN, json={"user": user, "token": TOKENS[user]})
    response.raise_for_status()
    assert TOKENS[user] not in response.text
    return response.json()


def assign(api, user, role, **options):
    response = api.put(f"{MEMBERS}/{user}", json={"role": role}, **options)
    response.raise_for_status()
    return response.json()


def create(api, name):
    response = api.post(PROJECTS, json={"name": name})
    assert response.status_code == 201, response.text
    return {"X-Eval-Project": response.json()["id"]}


def routes():
    for path, methods in app.openapi()["paths"].items():
        if path not in {BASE, LOGIN, LOGOUT}:
            for method in methods:
                yield method, re.sub(r"{[^}]+}", "missing", path)


def test_local_projects_keep_default_and_explicit_sqlite(monkeypatch, tmp_path):
    monkeypatch.delenv("EVAL_USERS_FILE", raising=False)
    with client() as api:
        assert api.get(BASE).json() == {
            "team": False,
            "authenticated": True,
            "user": None,
            "can_create": True,
            "projects": [DEFAULT],
        }
        cfg = api.get("/api/config").json()
        assert cfg["user"] is None and cfg["role"] == "admin"
        assert cfg["project"] == DEFAULT
        assert api.post(LOGIN, json={"user": "a", "token": "b"}).status_code == 403
        assert api.put(MEMBERS + "/kim", json={"role": "viewer"}).status_code == 403
        report = api.post("/api/runs", json=RUN).json()
        selected = create(api, "  Набор / A  ")
        cfg = api.get("/api/config", headers=selected).json()
        assert cfg["project"]["name"] == "Набор / A"
        assert api.post(PROJECTS, json={"name": "набор / a"}).status_code == 409
        for invalid in ("   ", "a" * 81, "a\x00b"):
            assert api.post(PROJECTS, json={"name": invalid}).status_code == 422
        assert api.get("/api/runs", headers=selected).json() == []
        assert api.get("/api/runs").json()[0]["id"] == report["id"]
        for suspect in ("", "unknown", "../default", "default,default"):
            response = api.get("/api/config", headers={"X-Eval-Project": suspect})
            assert response.status_code == 403
        with pytest.raises(ValueError):
            app.state.store.project("../default")
    monkeypatch.setenv("DATABASE_URL", "invalid")
    standalone = Store(sqlite_path=tmp_path / "standalone.sqlite3")
    assert standalone.dsn is None and standalone.runs() == []


def test_all_api_routes_require_login_and_no_tokens_in_errors_or_db(team, tmp_path):
    with client() as api:
        assert api.get(BASE).json() == {
            "team": True,
            "authenticated": False,
            "user": None,
            "can_create": False,
            "projects": [],
        }
        for method, path in routes():
            assert api.request(method, path, json={}).status_code == 401, (method, path)
        for payload in (
            {"user": "owner", "token": TOKENS["alex"]},
            {"user": "unknown", "token": TOKENS["owner"]},
            {"user": "owner", "token": [TOKENS["owner"]]},
            {"token": TOKENS["owner"]},
        ):
            response = api.post(LOGIN, json=payload)
            assert response.status_code in {401, 422}
            assert all(secret not in response.text for secret in TOKENS.values())
        response = api.post(LOGIN, json={"user": "owner", "token": TOKENS["owner"]})
        assert response.json()["projects"] == [DEFAULT]
        cookie = response.headers["Set-Cookie"]
        assert "HttpOnly" in cookie and "SameSite=strict" in cookie
        assert TOKENS["owner"] not in cookie
        session = api.cookies[workspace.COOKIE]
        assert api.get("/api/config").headers["cache-control"] == "no-store"
        assign(api, "alex", "admin")
        assert api.post(LOGOUT).json()["authenticated"] is False
        assert workspace.COOKIE not in api.cookies
        api.cookies.set(workspace.COOKIE, session)
        assert api.get("/api/runs").status_code == 401
    for db in tmp_path.glob("*.sqlite3*"):
        assert all(
            secret.encode() not in db.read_bytes()
            for secret in (*TOKENS.values(), session)
        )


def test_disabled_and_rotated_credentials_expiry_and_stale_tabs(team, monkeypatch):
    with client() as api:
        login(api)
        assign(api, "alex", "editor")
        login(api, "alex")
        other = {"X-Eval-User": "owner"}
        assert api.post("/api/runs", headers=other, json=RUN).status_code == 401
        assert api.post(LOGOUT, headers=other).status_code == 401
        assert api.get(BASE, headers=other).json()["user"] == "alex"
        assert api.get("/api/runs", headers={"X-Eval-User": "alex"}).json() == []
        configure(team, owner=TOKENS["owner"])
        assert api.get("/api/config").status_code == 401
        configure(team)
        assert api.get("/api/config").status_code == 401
        login(api, "alex")
        configure(team, **{**TOKENS, "alex": secrets.token_urlsafe(32)})
        assert not api.get(BASE).json()["authenticated"]
        assert (
            api.post(LOGIN, json={"user": "alex", "token": TOKENS["alex"]}).status_code
            == 401
        )
        login(api)
        monkeypatch.setattr(workspace, "monotonic", lambda: monotonic() + 13 * 3600)
        assert api.get("/api/config").status_code == 401


def test_invalid_directory_fails_closed_and_can_be_repaired(team):
    valid = TOKENS["owner"]
    with client() as api:
        login(api)
        team.unlink()
        assert api.get(BASE).status_code == 503
        for data in (
            "{",
            f'{{"owner":"a","users":{{"a":"{valid}","a":"{valid}"}}}}',
            json.dumps({"owner": "a", "users": {"a": valid, "b": valid}}),
            json.dumps({"owner": "a", "users": {"a": valid, "b": "short"}}),
            json.dumps({"owner": "a", "users": {"a": valid}, "enabled": False}),
            json.dumps({"owner": "a", "users": {"b": valid}}),
            json.dumps({"owner": "../a", "users": {"../a": valid}}),
        ):
            team.write_text(data, encoding="utf-8")
            response = api.get("/api/runs")
            assert response.status_code == 503 and valid not in response.text
        configure(team)
        assert api.get("/api/config").status_code == 401
        assert login(api)["authenticated"]


def test_cross_origin_denied_even_in_local_mode():
    with client() as api:
        headers = api.get("/").headers
        assert headers["x-frame-options"] == "DENY"
        assert headers["x-content-type-options"] == "nosniff"
        assert headers["cross-origin-resource-policy"] == "same-origin"
        for headers in (
            {"Origin": "http://localhost:7000"},
            {"Origin": "null"},
            {"Origin": "https://example.test"},
            {"Sec-Fetch-Site": "cross-site"},
            {"Sec-Fetch-Site": "same-site"},
        ):
            assert api.post("/api/runs", json=RUN, headers=headers).status_code == 403
            assert api.get(BASE, headers=headers).status_code == 403
        assert api.get("/api/runs").json() == []
        origin = {"Origin": "http://localhost:8000", "Sec-Fetch-Site": "same-origin"}
        assert api.post("/api/runs", json=RUN, headers=origin).status_code == 201


@pytest.mark.parametrize(
    "setting", ["EVAL_USERS_FILE", "EVAL_RUNNERS_FILE", "EVAL_SQLITE"]
)
def test_private_files_cannot_be_served_from_web(monkeypatch, tmp_path, setting):
    monkeypatch.setattr(workspace, "ROOT", tmp_path)
    public = tmp_path / "web"
    public.mkdir()
    target = public / "private"
    monkeypatch.setenv(setting, str(target))
    with pytest.raises(RuntimeError, match=setting), client():
        pytest.fail("Unsafe static file configuration")
    assert not target.exists()


@pytest.mark.parametrize("role", ["viewer", "reviewer", "editor", "admin"])
def test_access_matrix_covers_every_api_method(team, role):
    with client() as api:
        login(api)
        assign(api, "alex", role)
        report = api.post("/api/runs", json=RUN).json()
        key = report["id"]
        case = report["results"][0]["case"]["id"]
        decision = f"/api/review/{key}/{case}"
        label = f"/api/runs/{key}/labels/{case}"
        vote = {"revision": 0, "human_ok": True}
        api.put(decision, json=vote).raise_for_status()
        assert login(api, "alex")["can_create"] is False
        config = api.get("/api/config").json()
        assert config["user"] == "alex" and config["role"] == role
        for method, path in routes():
            if role == "reviewer":
                allowed = (method, path) in {
                    ("get", "/api/config"),
                    ("get", "/api/assignments"),
                    ("get", "/api/assignments/missing/queue"),
                    ("put", "/api/assignments/missing/votes/missing"),
                }
            elif path.startswith(MEMBERS):
                allowed = role == "admin"
            elif path == PROJECTS:
                allowed = False
            elif path.startswith("/api/assignments"):
                if method == "get" and path == "/api/assignments":
                    allowed = role != "viewer"
                elif path.endswith("/queue") or "/votes/" in path:
                    allowed = role == "reviewer"
                else:
                    allowed = role in {"admin", "editor"}
            elif method == "get" or path == "/api/quality/check":
                allowed = True
            elif method == "put" and path.startswith("/api/review/"):
                allowed = role != "viewer"
            else:
                allowed = role in {"admin", "editor"}
            # Invalid placeholders must reach the handler/validator only if allowed.
            result = api.request(method, path, json={})
            assert result.status_code in ({200, 404, 422} if allowed else {403}), (
                method,
                path,
                result.text,
            )

        check = {"run_id": key, "policy": POLICY}
        assert api.post("/api/quality/check", json=check).status_code == (
            403 if role == "reviewer" else 200
        )
        assert api.put(decision, json={**vote, "reviewer": "owner"}).status_code == 403
        assert api.put(decision, json=vote).status_code == (
            403 if role in {"viewer", "reviewer"} else 200
        )
        publication = {"correct": 2, "incorrect": 0, "previous": None}
        can_write = role in {"editor", "admin"}
        status = 200 if can_write else 403
        assert api.post(decision + "/publish", json=publication).status_code == status
        assert api.put(label, json={"human_ok": False}).status_code == status
        assert api.patch(label, json={"human_ok": True}).status_code == status
        assert api.post("/api/runs", json=RUN).status_code == (
            201 if can_write else 403
        )


def test_scoped_admin_can_manage_other_members_and_revocation_is_immediate(team):
    with client() as api:
        login(api)
        other = create(api, "Private")
        assign(api, "alex", "admin", headers=other)
        assign(api, "alex", "viewer")
        owner_cookie = api.cookies[workspace.COOKIE]
        api.cookies.clear()
        status = login(api, "alex")
        assert [p["role"] for p in status["projects"]] == ["viewer", "admin"]
        assert api.get(MEMBERS).status_code == 403
        for account in ("owner", "alex"):
            path = MEMBERS + "/" + account
            assert api.delete(path, headers=other).status_code == 403
            assert (
                api.put(path, headers=other, json={"role": "viewer"}).status_code == 403
            )
        result = assign(api, "kim", "reviewer", headers=other)
        assert sorted(result["users"]) == ["alex", "kim", "owner"]
        assert {"user": "owner", "role": "admin", "owner": True} in result["members"]
        assert (
            api.put(MEMBERS + "/kim", headers=other, json={"role": "owner"}).status_code
            == 422
        )
        assert (
            api.put(
                MEMBERS + "/fake", headers=other, json={"role": "admin"}
            ).status_code
            == 404
        )
        assert api.get("/api/config", headers=other).json()["role"] == "admin"

        # Another session changes permissions while Alex's cookie stays active.
        owner = {**other, "Cookie": f"{workspace.COOKIE}={owner_cookie}"}
        assign(api, "alex", "viewer", headers=owner)
        assert api.get(MEMBERS, headers=other).status_code == 403
        assert api.get("/api/config", headers=other).json()["role"] == "viewer"
        api.delete(MEMBERS + "/alex", headers=owner).raise_for_status()
        assert api.get("/api/config", headers=other).status_code == 403
        assert "Private" not in api.get(BASE, headers=other).text
        login(api, "kim")
        assert api.get("/api/config").status_code == 403
        assert api.get("/api/config", headers=other).json()["role"] == "reviewer"
        assert api.post(PROJECTS, json={"name": "new"}).status_code == 403


@pytest.mark.parametrize("database", ["sqlite", "postgres"])
def test_isolated_jobs_data_and_activity_survive_restart(team, database, monkeypatch):
    if database == "postgres":
        if not os.getenv("TEST_POSTGRES_URL"):
            pytest.skip("set TEST_POSTGRES_URL to a disposable database")
        monkeypatch.setenv("DATABASE_URL", os.environ["TEST_POSTGRES_URL"])

    recovered = Counter()
    recover = job_store.init

    def track(store):
        recovered[store.schema or store.path] += 1
        recover(store)

    monkeypatch.setattr(job_store, "init", track)
    with client() as api:
        login(api)
        queue = app.state.jobs
        a, b = create(api, uuid4().hex), create(api, uuid4().hex)
        assert queue is app.state.jobs
        secret = "private-" + uuid4().hex
        case = {"id": "test", "input": secret, "expected": 1}

        def post(path, payload):
            result = api.post("/api/" + path, headers=a, json=payload)
            result.raise_for_status()
            return result.json()["id"]

        dataset = post("datasets", {"name": secret, "cases": [case]})
        run = post("runs", RUN)
        evaluator = post(
            "evaluators",
            {"name": secret, "config": {"kind": "offline", "rule": "exact"}},
        )
        experiment = post("experiments", {**JOB, "name": secret, "prompt": secret})
        post("quality/policies", POLICY)
        job = post("jobs", JOB)
        deadline = monotonic() + 15
        while True:
            result = api.get("/api/jobs/" + job, headers=a).json()
            if result["status"] == "completed":
                break
            assert monotonic() < deadline and result["status"] != "failed", result
            sleep(0.02)

        page = api.get(f"/api/runs/{run}/page", headers=a)
        page.raise_for_status()
        selected = api.get(f"/api/review/{run}", headers=a).json()["selected"]
        review = f"/api/review/{run}/{selected['id']}"
        vote = {"revision": 0, "human_ok": True, "comment": secret}
        api.put(review, json=vote, headers=a).raise_for_status()
        assert api.put(review, json=vote, headers=a).status_code == 409
        assert api.post(f"/api/jobs/{job}/cancel", headers=b).status_code == 404
        for path in (
            f"datasets/{dataset}/export",
            f"runs/{run}/export",
            f"runs/{job}",
            f"jobs/{job}",
            f"review/{run}",
            f"traces/{run}",
            f"evaluators/{evaluator}",
            f"experiments/{experiment}/history",
        ):
            assert api.get("/api/" + path, headers=b).status_code == 404, path
        for path in ("jobs", "runs", "experiments", "evaluators", "quality/policies"):
            assert api.get("/api/" + path, headers=b).json() == []
        assert api.get("/api/analytics", headers=b).json()["total"] == 0
        events = api.get(ACTIVITY, headers=a).json()
        assert secret not in str(events) and TOKENS["owner"] not in str(events)
        assert [e["action"] for e in events].count("Saved review") == 1
        assert api.get(ACTIVITY + "?limit=1", headers=a).json() == events[:1]
        assert [e["action"] for e in api.get(ACTIVITY, headers=b).json()] == [
            "Created project"
        ]
        assign(api, "kim", "viewer", headers=a)
        assert len(recovered) >= 3 and set(recovered.values()) == {1}
        if database == "postgres":
            store = app.state.workspace.projects[a["X-Eval-Project"]][1]
            with store.session() as sql:
                assert sql(
                    "SELECT current_schema(),to_regclass('eval_projects')"
                ).fetchone() == ("eval_project_" + a["X-Eval-Project"], None)
        cookie = api.cookies[workspace.COOKIE]

    with client() as api:
        api.cookies.set(workspace.COOKIE, cookie)
        assert api.get("/api/config", headers=a).status_code == 401
        api.cookies.clear()
        login(api, "kim")
        assert api.get("/api/config", headers=a).json()["role"] == "viewer"
        assert api.get("/api/config", headers=b).status_code == 403
        assert api.get("/api/runs/" + job, headers=a).json()["id"] == job
        assert secret in api.get(f"/api/review/{run}", headers=a).text
        assert api.get(ACTIVITY, headers=a).json()[0]["action"] == "Assigned viewer"
        assert set(recovered.values()) == {2}
