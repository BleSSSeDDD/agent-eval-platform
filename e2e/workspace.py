"""Accounts, membership and project-specific navigation in a real browser."""

import json
from secrets import token_urlsafe

import pytest
from playwright.sync_api import expect

from agent_eval.api import app
from e2e.browser import visit


@pytest.fixture
def workspace(monkeypatch, tmp_path):
    monkeypatch.setenv("EVAL_SQLITE", str(tmp_path / "runs.sqlite3"))
    users = {"owner": token_urlsafe(), "reader": token_urlsafe()}
    path = tmp_path / "accounts.json"
    path.write_text(json.dumps({"owner": "owner", "users": users}), encoding="utf-8")
    monkeypatch.setenv("EVAL_USERS_FILE", str(path))
    with visit(app) as page:
        page.set_default_timeout(7000)
        page.goto("/studio.html#workspace")
        yield page, users


def login(page, name, token):
    page.get_by_label("Username").fill(name)
    page.get_by_label("Access token").fill(token)
    submit = page.get_by_role("button", name="Sign in")
    if token == "not-a-token":
        submit.click()
        return
    # reset() removes the sign-in form before the new document loads. A hash
    # navigation during that gap can cancel the reload and leave an empty page.
    with page.expect_event("domcontentloaded"):
        submit.click()
    expect(page.get_by_label("Username")).to_have_count(0)


def test_create_project_member_sign_in_and_download(workspace):
    page, users = workspace
    page.set_viewport_size({"width": 390, "height": 844})
    login(page, "owner", "not-a-token")
    expect(page.get_by_role("alert")).not_to_be_empty()
    login(page, "owner", users["owner"])
    page.get_by_label("Project name").fill("Team & QA")
    with (
        page.expect_event("domcontentloaded"),
        page.expect_response("**/api/workspace/projects") as created,
    ):
        page.get_by_role("button", name="Create project").click()
    assert created.value.status == 201
    active = page.locator(".project-item[aria-current=true]")
    expect(active).to_contain_text("Team & QA")
    page.get_by_role("combobox", name="Account").select_option("reader")
    page.get_by_role("button", name="Add member").click()
    expect(page.get_by_label("reader role")).to_have_value("viewer")
    assert page.evaluate("document.body.scrollWidth <= innerWidth")
    page.goto("/")
    page.get_by_role("button", name="Run v1 and v2").click()
    expect(page.get_by_role("region", name="Run history")).to_be_visible()
    run_id = page.url.split("#runs/")[1].split("?")[0]
    assert page.request.get("/api/runs").json() == []
    with page.context.expect_page() as tab:
        page.get_by_role("link", name="Analytics", exact=True).click(
            modifiers=["ControlOrMeta"]
        )
    other = tab.value
    expect(other.locator("select[name=baseline_id]")).to_have_value(run_id)
    assert "project=" in other.url
    other.close()
    page.goto("/studio.html#workspace")
    page.get_by_role("button", name="Sign out").click()
    login(page, "reader", users["reader"])
    page.goto("/#runs/" + run_id)
    expect(page.get_by_role("region", name="Run history")).to_be_visible()
    expect(page.get_by_role("button", name="New run")).to_have_count(0)
    expect(page.locator('[data-label="true"]')).to_be_disabled()
    with page.expect_download() as downloaded:
        page.get_by_role("button", name="Export JSON").click()
    assert json.loads(downloaded.value.path().read_bytes())["id"] == run_id
    page.goto("/studio.html#workspace")
    expect(page.get_by_role("button", name="Create project")).to_have_count(0)
    expect(page.get_by_role("button", name="Sign out")).to_be_visible()
    assert not any(
        token in page.evaluate("JSON.stringify([localStorage,sessionStorage])")
        for token in users.values()
    )


def test_workspace_access_after_membership_changes(workspace):
    page, users = workspace
    login(page, "reader", users["reader"])
    expect(page.get_by_role("heading", name="No projects yet")).to_be_visible()
    page.get_by_role("button", name="Sign out").click()
    login(page, "owner", users["owner"])
    page.goto("/studio.html#workspace")
    page.get_by_role("button", name="Add member").click()
    role = page.get_by_label("reader role")
    expect(role).to_have_value("viewer")
    role.select_option("reviewer")
    save = page.get_by_role("button", name="Save", exact=True)
    remove = page.get_by_role("button", name="Remove")
    # Hold the role update in flight so a fast local server cannot hide the race.
    endpoint = "**/api/workspace/members/reader"
    pending = []
    page.route(endpoint, pending.append, times=1)
    with page.expect_request(endpoint):
        save.click()
    expect(remove).to_be_disabled()
    expect(role).to_be_disabled()
    with page.expect_response(endpoint) as updated:
        pending.pop().continue_()
    assert updated.value.ok
    expect(role).to_be_enabled()
    expect(save).to_be_disabled()
    expect(role).to_have_value("reviewer")
    page.once("dialog", lambda dialog: dialog.accept())
    with page.expect_response(endpoint) as removed:
        remove.click()
    assert removed.value.ok
    expect(role).to_have_count(0)
    expect(page.get_by_role("button", name="Add member")).to_be_visible()
    page.reload()
    expect(page.get_by_role("button", name="Add member")).to_be_visible()
    expect(role).to_have_count(0)


def test_failed_membership_change_can_be_retried(workspace):
    page, users = workspace
    login(page, "owner", users["owner"])
    add = page.get_by_role("button", name="Add member")
    page.route(
        "**/api/workspace/members/reader",
        lambda route: route.fulfill(status=503, json={"detail": "Save failed"}),
        times=1,
    )
    add.click()
    members = page.get_by_role("region", name="Members")
    expect(members.get_by_role("alert")).to_have_text("Save failed")
    expect(members.get_by_label("Account")).to_be_enabled()
    expect(add).to_be_enabled()
    add.click()
    expect(page.get_by_label("reader role")).to_have_value("viewer")


def test_signout_clears_another_tab(workspace):
    page, users = workspace
    login(page, "owner", users["owner"])
    expect(page.get_by_role("button", name="Sign out")).to_be_visible()
    other = page.context.new_page()
    other.goto("/")
    expect(other.get_by_role("heading", name="Evaluation runs")).to_be_visible()
    page.get_by_role("button", name="Sign out").click()
    expect(other.get_by_role("heading", name="Sign in")).to_be_visible()
    expect(other.get_by_role("heading", name="Evaluation runs")).to_have_count(0)
    other.close()
