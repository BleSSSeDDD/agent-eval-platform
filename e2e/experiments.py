"""Verify repeatable experiment snapshots and re-scoring with local fixtures."""

import json

import pytest
from playwright.sync_api import expect

from agent_eval.api import app
from e2e.browser import visit


@pytest.fixture
def studio(tmp_path, monkeypatch):
    for key in (
        "DATABASE_URL",
        "EVAL_RUNNERS_FILE",
        "LANGFUSE_BASE_URL",
        "OLLAMA_MODEL",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("EVAL_SQLITE", str(tmp_path / "experiments.sqlite3"))
    with visit(app) as page:
        page.set_default_timeout(10000)
        page.goto("/studio.html#experiments")
        yield page


def test_experiment_versions_and_repeat(studio):
    page = studio
    page.get_by_label("Experiment name").fill("Vacancy checks")
    page.get_by_label("Prompt revision").fill("p1")
    page.get_by_label("Prompt text").fill("<b>test</b>\n")
    page.get_by_role("button", name="Save experiment").click()
    snapshot = page.get_by_role("region", name="Snapshot", exact=True)
    expect(snapshot).to_contain_text("Revision 1")
    revision = page.get_by_role("combobox", name="Revision", exact=True)
    first = revision.input_value()
    page.get_by_label("Repetitions").fill("2")
    expect(page.get_by_text("2 × 4 cases", exact=False)).to_be_visible()
    page.get_by_role("button", name="Launch").click()
    expect(page.get_by_text("completed", exact=True)).to_have_count(2, timeout=10000)
    page.get_by_label("Repetitions").fill("1")
    page.get_by_role("button", name="Repeat batch").click()
    expect(page.get_by_label("Repetitions")).to_have_value("2")
    page.get_by_role("link", name="New revision").click()
    expect(page.get_by_label("Experiment name")).not_to_be_editable()
    expect(page.get_by_label("Prompt text")).to_have_value("<b>test</b>\n")
    page.get_by_role("combobox", name="Runner", exact=True).select_option("demo-v2")
    page.get_by_label("Prompt revision").fill("p2")
    page.get_by_role("button", name="Save revision 2").click()
    expect(snapshot).to_contain_text("Revision 2")
    expect(snapshot).to_contain_text("Report version v2")
    expect(page.get_by_role("article")).to_have_count(0)
    revision.select_option(first)
    expect(page.get_by_text("completed", exact=True)).to_have_count(2)
    with page.expect_download() as downloaded:
        page.get_by_role("link", name="Export JSON").click()
    archive = json.loads(downloaded.value.path().read_bytes())
    assert archive["experiment"]["prompt"] == "<b>test</b>\n"
    assert len(archive["batches"][0]["items"]) == 2
    assert page.locator("pre b").count() == 0


def test_mobile_rescore(studio):
    page = studio
    response = page.request.post(
        "/api/evaluators",
        data={"name": "Text", "config": {"kind": "offline", "rule": "exact"}},
    )
    assert response.ok
    page.set_viewport_size({"width": 390, "height": 844})
    page.get_by_label("Experiment name").fill("Mobile")
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    page.get_by_role("button", name="Save experiment").click()
    page.get_by_role("button", name="Launch").click()
    page.get_by_role("button", name="Re-score").click()
    dialog = page.get_by_role("dialog")
    expect(dialog).to_contain_text("Text · v1")
    dialog.get_by_role("button", name="Save re-score").click()
    expect(page.get_by_role("article")).to_have_count(2)
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    newest = page.get_by_role("article").first
    expect(newest).to_contain_text("Text · v1")
    newest.get_by_role("button", name="Re-score").click()
    expect(dialog).to_contain_text("Dataset checks")
    dialog.get_by_role("button", name="Cancel").click()
    newest.get_by_role("link", name="Source").click()
    expect(page.get_by_role("region", name="Run history")).to_be_visible()
