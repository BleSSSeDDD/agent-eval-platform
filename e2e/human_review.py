"""Local multi-reviewer workflow, including stale browser state."""

import pytest
from playwright.sync_api import expect

from agent_eval.api import app
from e2e.browser import visit


@pytest.fixture
def studio(monkeypatch, tmp_path):
    for name in (
        "LANGFUSE_BASE_URL",
        "OLLAMA_MODEL",
        "DATABASE_URL",
        "EVAL_RUNNERS_FILE",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("EVAL_SQLITE", str(tmp_path / "reviews.sqlite3"))
    with visit(app) as page:
        page.set_default_timeout(7000)
        yield page


def _choose(page, name):
    page.get_by_label("Local reviewer", exact=True).fill(name)
    page.get_by_role("button", name="Use alias").click()
    expect(page.locator(".review-vote legend")).to_contain_text(name)


def _save(page, label, comment=""):
    page.get_by_role("radio", name=label, exact=True).check()
    page.get_by_label("Comment", exact=True).fill(comment)
    with page.expect_response(
        lambda r: "/api/review/" in r.url and r.request.method == "GET"
    ):
        page.get_by_role("button", name="Save review").click()
    expect(page.locator("#workspace .view")).not_to_have_attribute("aria-busy", "true")


def test_unsaved_comment_survives_cancelled_navigation(studio):
    page = studio
    run = page.request.post(
        "/api/runs", data={"dataset_id": "demo", "version": "v2"}
    ).json()
    page.goto("/studio.html#review?run=" + run["id"])
    _choose(page, "Ana")
    comment = page.get_by_label("Comment", exact=True)
    comment.fill("Draft")
    for link in ("Inspect trace", "Open report"):
        page.once("dialog", lambda dialog: dialog.dismiss())
        with page.expect_event("dialog"):
            page.get_by_role("link", name=link).click(no_wait_after=True)
        expect(comment).to_have_value("Draft")
        assert "#review?" in page.url
    page.once("dialog", lambda dialog: dialog.accept())
    page.get_by_role("link", name="Inspect trace").click()
    expect(page.locator(".trace-tree")).to_be_visible()


def test_multi_reviewer_and_publish(studio):
    page = studio
    page.goto("/studio.html#review")
    expect(page.get_by_text("No runs yet", exact=True)).to_be_visible()
    run = page.request.post(
        "/api/runs", data={"dataset_id": "demo", "version": "v2"}
    ).json()
    key = run["id"]
    case = run["results"][0]["case"]["id"]
    page.goto(f"/studio.html#review?run={key}&case={case}")
    _choose(page, "Ana")
    note = '<img src="bogus" onerror="alert(1)"> & \n проверить'
    _save(page, "Correct", note)
    _choose(page, "Ivan")
    expect(page.locator(".review-shared")).to_have_count(0)
    expect(page.get_by_text(note)).to_have_count(0)
    _save(page, "Incorrect", "Missing context")
    page.get_by_label("Hide other reviews").uncheck()
    expect(page.get_by_text("Votes are tied.", exact=False)).to_be_visible()
    page.get_by_label("Queue filter").select_option("disagreements")
    expect(page.locator(".review-pages")).to_contain_text("1–1 of 1")
    page.locator(".review-notes summary").click()
    expect(page.locator(".review-notes")).to_contain_text(note)
    expect(page.locator(".review-notes img")).to_have_count(0)
    page.locator(".review-agreement summary").click()
    expect(page.locator(".review-agreement tbody")).to_contain_text("0 / 1")
    _choose(page, "Rui")
    expect(page.get_by_label("Hide other reviews")).to_be_checked()
    expect(page.locator(".review-shared")).to_have_count(0)
    _save(page, "Correct")
    assert page.request.get("/api/runs/" + key).json()["results"][0]["human_ok"] is None
    page.get_by_label("Hide other reviews").uncheck()
    page.get_by_role("button", name="Publish majority · Correct").click()
    expect(page.get_by_text("The shared label matches the majority.")).to_be_visible()
    assert page.request.get("/api/runs/" + key).json()["results"][0]["human_ok"] is True
    page.reload()
    expect(page.get_by_role("radio", name="Correct", exact=True)).to_be_checked()
    _choose(page, "Ivan")
    expect(page.get_by_label("Comment", exact=True)).to_have_value("Missing context")
    page.get_by_label("Hide other reviews").uncheck()
    page.get_by_label("Queue filter").select_option("disagreements")
    expect(page.locator(".review-pages")).to_contain_text("1–1 of 1")
    _save(page, "Correct", "Resolved")
    expect(page.get_by_text("No matching cases")).to_be_visible()
    page.get_by_role("button", name="Show all cases").click()
    expect(page.locator(".review-shared")).to_contain_text("3 correct")
    page.set_viewport_size({"width": 390, "height": 844})
    page.locator(".review-agreement summary").click()
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    page.get_by_role("link", name="Inspect trace").click()
    expect(page.get_by_role("heading", name="Trace explorer")).to_be_visible()


def test_paging_search_and_stale_review(studio):
    page = studio
    cases = [{"id": f"c_{i}", "input": i, "expected": i} for i in range(26)]
    data = page.request.post(
        "/api/datasets", data={"name": "Test", "cases": cases}
    ).json()
    run = page.request.post(
        "/api/runs",
        data={
            "dataset_id": data["id"],
            "version": "one",
            "predictions": [{"id": c["id"], "output": c["expected"]} for c in cases],
        },
    ).json()
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto("/studio.html#review")
    _choose(page, "Miles")
    page.get_by_role("button", name="Next page").click()
    expect(page.get_by_role("heading", name="c_25")).to_be_visible()
    page.get_by_label("Search case IDs").fill("c_20")
    page.get_by_role("button", name="Find").click()
    expect(page.get_by_role("heading", name="c_20")).to_be_visible()
    path = "/api/review/" + run["id"] + "/c_20"
    assert page.request.put(
        path, data={"reviewer": "Miles", "revision": 0, "human_ok": False}
    ).ok
    page.get_by_role("radio", name="Correct", exact=True).check()
    page.get_by_role("button", name="Save review").click()
    expect(page.locator(".review-vote [role=alert]")).to_contain_text(
        "changed elsewhere"
    )
    page.once("dialog", lambda dialog: dialog.accept())
    page.get_by_role("button", name="Refresh").click()
    expect(page.get_by_role("radio", name="Incorrect", exact=True)).to_be_checked()
    page.get_by_label("Queue filter").select_option("pending")
    expect(page.get_by_text("No matching cases")).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
