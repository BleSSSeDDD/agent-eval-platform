"""Blind assignments in Studio, from a judged run through independent votes."""

import json
from secrets import token_urlsafe

import pytest
from playwright.sync_api import expect

from agent_eval.api import app
from agent_eval.integrations import Ollama, Verdict
from e2e.browser import visit


@pytest.fixture(autouse=True)
def setup(monkeypatch, tmp_path):
    monkeypatch.setenv("EVAL_SQLITE", str(tmp_path / "reviews.sqlite3"))
    monkeypatch.setenv("OLLAMA_MODEL", "private-judge")
    monkeypatch.setattr(
        Ollama,
        "__call__",
        lambda *args: Verdict(passed=False, reason="private-reason"),
    )


@pytest.fixture
def studio():
    with visit(app) as page:
        page.set_default_timeout(7000)
        yield page


def judged_run(page, headers=None):
    cases = [
        {"id": f"private-{i}", "input": i, "expected": 42, "match": "judge"}
        for i in range(3)
    ]
    dataset = page.request.post(
        "/api/datasets", headers=headers, data={"name": "Test", "cases": cases}
    ).json()
    run = page.request.post(
        "/api/runs",
        headers=headers,
        data={
            "dataset_id": dataset["id"],
            "version": "private-version",
            "judge": True,
            "predictions": [{"id": c["id"], "output": "42"} for c in cases],
        },
    ).json()
    return run["id"]


def vote(page, label):
    page.get_by_role("radio", name=label, exact=True).check()
    page.get_by_role("button", name="Save vote").click()


def test_independent_reviews_and_disputes(studio):
    page = studio
    key = judged_run(page)
    page.request.post("/api/runs", data={"dataset_id": "demo", "version": "v1"})
    page.set_viewport_size({"width": 320, "height": 720})
    page.goto("/studio.html#review?run=" + key)
    page.get_by_role("link", name="Assignments").click()
    run = page.get_by_label("Judged run")
    expect(run).to_have_value(key)
    expect(run.locator("option")).to_have_count(1)
    page.get_by_label("Reviewer 1").fill("Alex")
    page.get_by_label("Reviewer 2").fill("Kim")
    page.get_by_label("Arbiter").fill("alex")
    assign = page.get_by_role("button", name="Assign reviews")
    assign.click()
    expect(page.get_by_role("alert")).to_contain_text("three different")
    page.get_by_label("Arbiter").fill("Sam")
    guidance = "Check <number> and type"
    page.get_by_label("Review guidance").fill(guidance)
    assert page.evaluate("document.body.scrollWidth <= innerWidth")
    with page.expect_response("**/api/assignments") as saved:
        assign.click()
    assignment = saved.value.json()["id"]
    compare = page.get_by_role("link", name="Compare with judge")
    alex = page.get_by_role("link", name="Open queue for Alex")
    expect(alex).to_be_visible()
    expect(compare).to_have_count(0)
    assert page.evaluate("document.body.scrollWidth <= innerWidth")
    alex.click()
    expect(page.get_by_text(guidance)).to_be_visible()
    expect(page.locator("main number")).to_have_count(0)
    expect(page.locator("main")).not_to_contain_text("private-")
    expect(page.locator("main")).not_to_contain_text("Kim")
    expect(page.locator(".split pre")).to_have_text(["42", '"42"'])
    assert page.evaluate("document.body.scrollWidth <= innerWidth")
    page.get_by_role("button", name="Next", exact=True).click()
    expect(page.locator("main h2")).to_have_text("Case 2 of 3")
    page.get_by_role("button", name="Previous").click()
    page.get_by_role("radio", name="Correct", exact=True).check()
    page.once("dialog", lambda dialog: dialog.dismiss())
    with page.expect_event("dialog") as warning:
        page.get_by_role("link", name="Analytics").click()
    assert "Leave blind review" in warning.value.message
    expect(page.get_by_role("radio", name="Correct", exact=True)).to_be_checked()
    vote(page, "Correct")
    expect(page.locator("main")).to_contain_text("1 / 3 saved")
    page.reload()
    expect(page.locator("main h2")).to_have_text("Case 2 of 3")
    vote(page, "Unsure")
    vote(page, "Incorrect")
    expect(page.get_by_text("Review complete.")).to_be_visible()
    page.get_by_role("link", name="Back to assignments").click()
    page.get_by_role("link", name="Open queue for Kim").click()
    expect(page.locator("main")).not_to_contain_text("Alex")
    expect(page.locator("input:checked")).to_have_count(0)
    for label in ("Incorrect", "Correct", "Incorrect"):
        vote(page, label)
    page.get_by_role("link", name="Back to assignments").click()
    expect(page.locator("main")).to_contain_text("0 of 1 disputes resolved")
    page.get_by_role("link", name="Open disputes for Sam").click()
    expect(page.locator("main h2")).to_have_text("Case 1 of 1")
    expect(page.locator("main")).not_to_contain_text("Alex")
    vote(page, "Correct")
    page.get_by_role("link", name="Back to assignments").click()
    expect(page.locator("main")).to_contain_text("1 of 1 disputes resolved")
    expect(compare).to_have_attribute(
        "href", "./validation.html#assignment=" + assignment
    )
    compare.click()
    expect(page.locator("#subtitle")).to_contain_text("private-judge")
    expect(page.locator("#coverage")).to_contain_text("2 / 3 paired")
    expect(page.locator("#rows")).to_contain_text("Tiebreaker · Yes")
    result = page.request.get("/api/runs/" + key).json()
    assert all(r["human_ok"] is None for r in result["results"])


def test_pending_save_and_stale_tab(studio):
    page = studio
    key = judged_run(page)
    assignment = page.request.post(
        "/api/assignments",
        data={"run_id": key, "reviewers": ["Lee", "Sam"], "arbiter": "Kit"},
    ).json()["id"]
    page.goto(f"/studio.html#assignments?id={assignment}&reviewer=Other")
    expect(page.get_by_role("heading", name="Assignment unavailable")).to_be_visible()
    page.get_by_role("link", name="Back to assignments").click()
    page.get_by_role("link", name="Open queue for Lee").click()
    expect(page.locator("main h2")).to_have_text("Case 1 of 3")
    pending = []
    page.route("**/votes/*", pending.append, times=1)
    with page.expect_request("**/votes/*") as request:
        vote(page, "Incorrect")
    expect(page.locator(".assignment-case")).to_have_attribute("inert", "")
    assert page.request.put(
        request.value.url, data={"reviewer": "Lee", "vote": "yes"}
    ).ok
    pending.pop().continue_()
    expect(page.get_by_role("alert")).to_contain_text("already recorded")
    expect(page.get_by_role("button", name="Save vote")).to_be_disabled()
    page.get_by_role("button", name="Refresh").click()
    expect(page.locator("main h2")).to_have_text("Case 2 of 3")
    page.get_by_role("button", name="Previous").click()
    expect(page.locator("main")).to_contain_text("Your vote · Correct")
    expect(page.get_by_role("button", name="Save vote")).to_have_count(0)


def test_project_reviewer_has_only_personal_queue(monkeypatch, tmp_path):
    users = {u: token_urlsafe() for u in ("owner", "alex", "kim", "sam")}
    path = tmp_path / "accounts.json"
    path.write_text(json.dumps({"owner": "owner", "users": users}), encoding="utf-8")
    monkeypatch.setenv("EVAL_USERS_FILE", str(path))
    with visit(app) as page:
        page.set_default_timeout(7000)
        api = page.request
        login = "/api/workspace/login"
        assert api.post(login, data={"user": "owner", "token": users["owner"]}).ok
        project = api.post("/api/workspace/projects", data={"name": "QA"}).json()["id"]
        headers = {"X-Eval-Project": project}
        members = "/api/workspace/members/"
        for person in ("alex", "kim", "sam"):
            assert api.put(
                members + person, headers=headers, data={"role": "reviewer"}
            ).ok
        judged_run(page, headers)
        url = f"/studio.html?project={project}#assignments"
        page.goto(url)
        page.get_by_label("Reviewer 1").select_option("alex")
        page.get_by_label("Reviewer 2").select_option("kim")
        page.get_by_label("Arbiter").select_option("sam")
        page.get_by_role("button", name="Assign reviews").click()
        expect(page.locator(".assignment-group")).to_contain_text("kim")
        expect(page.get_by_role("link", name="Open queue")).to_have_count(0)
        assert api.post("/api/workspace/logout").ok
        assert api.post(login, data={"user": "alex", "token": users["alex"]}).ok
        requests = []
        page.on("request", lambda r: requests.append(r.url))
        page.reload()
        expect(page.get_by_role("heading", name="My assignments")).to_be_visible()
        expect(page.locator("main")).not_to_contain_text("kim")
        expect(page.get_by_role("button", name="Assign reviews")).to_have_count(0)
        page.get_by_role("link", name="Open queue for alex").click()
        expect(page.locator("main h2")).to_have_text("Case 1 of 3")
        expect(page.locator("main")).not_to_contain_text("private-")
        with page.expect_request("**/votes/*") as request:
            vote(page, "Correct")
        assert request.value.post_data_json == {"vote": "yes"}
        expect(page.locator("main")).to_contain_text("1 / 3 saved")
        for path, target in (
            ("/", "runs"),
            ("/validation.html", "assignment=hidden"),
            ("/studio.html", "traces"),
        ):
            page.goto(f"{path}?project={project}#{target}")
            expect(page.get_by_role("heading", name="My assignments")).to_be_visible()
            expect(page.locator("#sections a")).to_have_text(
                ["My assignments", "Workspace"]
            )
            assert page.url.endswith("#assignments")
        page.locator('#sections [href="#workspace"]').click()
        expect(page.locator("[data-logout]")).to_be_visible()
        expect(page.locator("#events")).to_have_count(0)
        assert not any("/api/runs" in r or "reviewer=" in r for r in requests)
        assert not any(
            "/api/workspace/activity" in r or "/api/judge-history" in r
            for r in requests
        )
        config = api.get("/api/config", headers=headers).json()
        assert set(config) == {"user", "project", "role"}
        for endpoint in ("runs", "workspace/activity", "judge-history", "datasets"):
            assert api.get("/api/" + endpoint, headers=headers).status == 403
