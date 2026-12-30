"""Blind assignments in Studio, from a judged run through independent votes."""

import json
from io import BytesIO
from secrets import token_urlsafe
from zipfile import ZipFile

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
        "href", "./validation.html?project=default#assignment=" + assignment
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


def test_refresh_keeps_new_assignment_draft(studio):
    page = studio
    key = judged_run(page)
    page.goto("/studio.html#assignments")
    form = page.get_by_role("form", name="New assignment")
    values = {
        "Reviewer 1": "Ann",
        "Reviewer 2": "Ben",
        "Arbiter": "Kit",
        "Review guidance": "Check <units>.\nKeep this line.",
    }
    for label, value in values.items():
        form.get_by_label(label).fill(value)
    new = judged_run(page)
    assert page.request.post(
        "/api/assignments",
        data={"run_id": new, "reviewers": ["Lee", "Sam"], "arbiter": "Kit"},
    ).ok
    refresh = page.get_by_role("button", name="Refresh")
    refresh.press("Enter")
    expect(page.get_by_role("link", name="Open queue for Lee")).to_be_visible()
    expect(refresh).to_be_focused()
    expect(form.get_by_label("Judged run")).to_have_value(key)
    expect(form.get_by_label("Judged run").locator("option")).to_have_count(2)
    for label, value in values.items():
        expect(form.get_by_label(label)).to_have_value(value)


def test_compare_answers_in_new_tab_saves_in_source_project(studio):
    page = studio
    api = page.request
    project = api.post("/api/workspace/projects", data={"name": "Trial study"}).json()
    query = "?project=" + project["id"]
    headers = {"X-Eval-Project": project["id"]}

    def kit(run):
        response = api.post(
            "/api/runs/" + run + "/blind-review", headers=headers, data={}
        )
        with ZipFile(BytesIO(response.body())) as archive:
            return json.loads(archive.read("organizer.json"))

    def upload(selector, data):
        other.locator(selector).set_input_files(
            {
                "name": "test.json",
                "mimeType": "application/json",
                "buffer": json.dumps(data).encode(),
            }
        )

    run = judged_run(page, headers)
    key, second = kit(run), kit(judged_run(page, headers))
    page.goto("/studio.html" + query + "#review?run=" + run)
    page.get_by_text("Independent review", exact=True).click()
    link = page.get_by_role("link", name="Compare answers")
    expect(link).to_have_attribute("href", "./validation.html" + query)
    with page.context.expect_page() as tab:
        link.click(modifiers=["ControlOrMeta"])
    other = tab.value
    other.bring_to_front()
    other.set_default_timeout(7000)
    expect(other.locator("#environment")).to_contain_text("Trial study")
    other.locator("#upload").click()
    upload("#key", key)
    answers = {
        row["key"]: {"answer": "yes" if i else "no"}
        for i, row in enumerate(key["items"])
    }
    for label in ("first", "second"):
        upload(
            "#" + label,
            {"version": key["version"], "reviewer": label, "answers": answers},
        )
    other.locator("#compare").click()
    other.locator("#versions").click()
    upload("#more-keys", second)
    expect(other.locator("#judges li")).to_have_count(2)
    other.locator("#confirm-criterion").check()
    other.locator("#show-comparison").click()
    other.locator('[data-view="history"]').click()
    expect(other.locator("#history-location")).to_contain_text("Trial study")
    expect(other.locator("#saved")).to_contain_text("No comparisons saved")
    other.locator("#save-name").fill("Independent check")
    with other.expect_response(
        lambda r: r.request.method == "POST" and r.url.endswith("/api/judge-history"),
        timeout=12000,
    ) as stored:
        other.locator("#store").click()
    assert stored.value.status == 201, stored.value.text()
    assert stored.value.request.headers["x-eval-project"] == project["id"]
    expect(other.locator("#saved")).to_contain_text("Independent check")
    assert len(api.get("/api/judge-history", headers=headers).json()["items"]) == 1
    assert api.get("/api/judge-history").json()["items"] == []
    other.close()

    page.get_by_role("link", name="Sessions").click()
    validation = page.get_by_role("link", name="Judge validation")
    expect(validation).to_have_attribute(
        "href", page.url.split("research.html")[0] + "validation.html" + query
    )
    validation.press("Enter")
    expect(page.locator("#environment")).to_contain_text("Trial study")
    for invalid in ("", "missing", "default&project=" + project["id"]):
        page.goto("/validation.html?project=" + invalid)
        expect(page.get_by_role("heading", name="Project unavailable")).to_be_visible()
        expect(page.locator("#store")).to_have_count(0)


def test_arbiter_checks_for_new_disputes_before_finishing(studio):
    page = studio
    key = judged_run(page)
    assignment = page.request.post(
        "/api/assignments",
        data={"run_id": key, "reviewers": ["Lee", "Sam"], "arbiter": "Kit"},
    ).json()["id"]
    path = "/api/assignments/" + assignment
    cards = page.request.get(path + "/queue?reviewer=Lee").json()["cards"]

    def dispute(index):
        for name, value in (("Lee", "yes"), ("Sam", "no")):
            assert page.request.put(
                path + "/votes/" + cards[index]["key"],
                data={"reviewer": name, "vote": value},
            ).ok

    dispute(1)
    page.goto(f"/studio.html#assignments?id={assignment}&reviewer=Kit")
    expect(page.locator("main h2")).to_have_text("Case 1 of 1")
    dispute(0)  # The newly disputed card sorts before the one being reviewed.
    vote(page, "Correct")
    expect(page.locator("main h2")).to_have_text("Case 1 of 2")
    expect(page.locator("[data-count]")).to_contain_text("1 / 2 saved")
    complete = page.get_by_text("All current disputes reviewed.")
    expect(complete).to_have_count(0)
    page.route("**/queue?reviewer=Kit", lambda r: r.fulfill(status=503), times=1)
    vote(page, "Incorrect")
    expect(page.get_by_role("alert")).to_contain_text("Vote saved. Refresh")
    expect(complete).to_have_count(0)
    expect(page.get_by_role("button", name="Save vote")).to_be_disabled()
    page.get_by_role("button", name="Refresh").click()
    expect(complete).to_be_visible()
    expect(page.locator("[data-count]")).to_contain_text("2 / 2 saved")


def accounts(monkeypatch, tmp_path, *extra):
    users = {u: token_urlsafe() for u in ("owner", "alex", "kim", "sam", *extra)}
    path = tmp_path / "accounts.json"
    path.write_text(json.dumps({"owner": "owner", "users": users}), encoding="utf-8")
    monkeypatch.setenv("EVAL_USERS_FILE", str(path))
    return users


def test_project_reviewer_has_only_personal_queue(monkeypatch, tmp_path):
    users = accounts(monkeypatch, tmp_path)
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


def test_role_change_and_reassignment(monkeypatch, tmp_path):
    users = accounts(monkeypatch, tmp_path, "eve", "max", "former_viewer")
    with visit(app) as page:
        page.set_default_timeout(7000)
        page.set_viewport_size({"width": 320, "height": 720})
        api = page.request

        def login(name):
            assert api.post(
                "/api/workspace/login", data={"user": name, "token": users[name]}
            ).ok

        login("owner")
        for user in users:
            if user != "owner":
                role = "viewer" if user == "former_viewer" else "reviewer"
                assert api.put("/api/workspace/members/" + user, data={"role": role}).ok
        assignment = api.post(
            "/api/assignments",
            data={
                "run_id": judged_run(page),
                "reviewers": ["alex", "kim"],
                "arbiter": "sam",
            },
        ).json()["id"]
        path = "/api/assignments/" + assignment
        assert api.put(
            "/api/workspace/members/former_viewer", data={"role": "reviewer"}
        ).ok
        for user, value in (("alex", "yes"), ("kim", "no"), ("sam", "unknown")):
            login(user)
            card = api.get(path + "/queue").json()["cards"][0]
            assert api.put(path + "/votes/" + card["key"], data={"vote": value}).ok
        login("owner")
        page.goto("/studio.html#workspace")
        row = page.locator('[data-user="alex"]')
        role = row.get_by_label("alex role")
        role.select_option("viewer")
        save = row.get_by_role("button", name="Save")
        page.once("dialog", lambda dialog: dialog.dismiss())
        with page.expect_event("dialog") as warning:
            save.click()
        assert "permanently" in warning.value.message
        assert "reports" in warning.value.message
        expect(save).to_be_enabled()
        page.once("dialog", lambda dialog: dialog.accept())
        save.click()
        expect(
            page.get_by_role("link", name="Reassign remaining cards")
        ).to_be_visible()
        role.select_option("reviewer")
        save.click()
        expect(page.get_by_role("link", name="Reassign remaining cards")).to_have_count(
            0
        )
        page.once("dialog", lambda dialog: dialog.accept())
        page.locator('[data-user="kim"] [data-remove]').click()
        page.get_by_role("link", name="Reassign remaining cards").click()
        group = page.locator(".assignment-group")
        expect(group).to_contain_text("Draft · Revision 3")
        expect(group.get_by_text("· Unavailable", exact=True)).to_have_count(2)
        expect(group).to_contain_text("“Unsure” votes (1)")
        assert page.evaluate("document.body.scrollWidth <= innerWidth")
        new = group.get_by_label("Replacement for alex")
        expect(new.locator("option")).to_have_text(["Select a reviewer", "eve", "max"])
        new.select_option("eve")
        new.press("Tab")
        page.keyboard.press("Enter")
        expect(group.locator("h2")).to_be_focused()
        expect(group).to_contain_text("Previously · alex · 1 saved")
        expect(group).to_contain_text("Revision 4")
        arbiter = group.get_by_label("Replacement for sam")
        expect(arbiter.locator("option")).to_have_text(["Select a reviewer", "max"])
        arbiter.select_option("max")
        group.locator('[data-reviewer="sam"] button').click()
        expect(group).to_contain_text("Previously · sam · 1 saved · 1 reopened")
        expect(group).to_contain_text("Revision 5")
        expect(group).to_contain_text("ask an admin to add another reviewer")
        assert page.evaluate("document.body.scrollWidth <= innerWidth")
        login("eve")
        page.reload()
        page.get_by_role("link", name="Open queue for eve").click()
        expect(page.locator("main h2")).to_have_text("Case 1 of 2")
        expect(page.locator("main")).not_to_contain_text("alex")
