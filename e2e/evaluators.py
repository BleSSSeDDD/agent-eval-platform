"""Studio evaluator flows using the built-in metrics and a stubbed Ollama judge."""

import pytest
from playwright.sync_api import expect

from agent_eval.api import app
from agent_eval.integrations import Ollama, Verdict
from e2e.browser import visit


@pytest.fixture
def studio(tmp_path, monkeypatch):
    for name in (
        "LANGFUSE_BASE_URL",
        "DATABASE_URL",
        "EVAL_RUNNERS_FILE",
        "OLLAMA_MODEL",
        "OLLAMA_MODELS",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("EVAL_SQLITE", str(tmp_path / "evaluators.sqlite3"))
    with visit(app) as page:
        page.set_default_timeout(10000)
        page.goto("/studio.html#evaluators")
        expect(page.get_by_role("heading", name="New evaluator")).to_be_visible()
        yield page


def test_publish_test_and_use_version(studio):
    page = studio
    name = "Facts & <examples>"
    editor = page.get_by_role("region", name="Evaluator editor")
    history = page.get_by_role("region", name="Version history")
    sample = page.get_by_role("region", name="Try evaluator")
    test = sample.get_by_role("button", name="Test draft")
    result = sample.get_by_role("status")
    expect(history).to_contain_text("Save your first draft")
    page.get_by_role("combobox", name="Rule", exact=True).select_option("keywords")
    page.get_by_label("Keywords").fill("Paris\nFrance")
    test.click()
    expect(result).to_contain_text("Failed · 50%")
    page.get_by_label("Minimum score").fill("50")
    expect(result).to_be_empty()
    test.click()
    expect(result).to_contain_text("Passed · 50%")
    page.get_by_label("Evaluator name").fill(name)
    expect(result).to_contain_text("Passed · 50%")
    editor.get_by_role("button", name="Save v1").click()
    first = history.get_by_role("link", name=name + " · v1")
    expect(first).to_be_visible()
    expect(page.get_by_label("Keywords")).to_have_value("Paris\nFrance")
    expect(page.get_by_label("Evaluator name")).not_to_be_editable()
    page.get_by_label("Evaluator type").select_option("python")
    expect(page.get_by_label("Metric version")).to_have_value("token-f1@2")
    page.get_by_label("Agent answer").fill("Paris Paris")
    test.click()
    expect(result).to_contain_text("Passed · 66.67%")
    editor.get_by_role("button", name="Save v2").click()
    expect(history.get_by_role("link", name=name + " · v2")).to_be_visible()
    page.reload()
    expect(page.get_by_label("Evaluator type")).to_have_value("python")
    expect(page.get_by_label("Metric version")).to_have_value("token-f1@2")
    page.get_by_label("Find evaluator").fill("unknown")
    expect(history).to_contain_text("No matching evaluators")
    page.get_by_label("Find evaluator").clear()
    first.click()
    expect(page.get_by_role("combobox", name="Rule", exact=True)).to_have_value(
        "keywords"
    )
    expect(editor.get_by_role("button", name="Save v3")).to_be_visible()
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    editor.get_by_role("link", name="Use v1 in job").click()
    selected = page.get_by_role("combobox", name="Evaluator", exact=True).locator(
        "option:checked"
    )
    expect(selected).to_have_text(name + " · v1")
    expect(page.get_by_label("Ollama judge")).to_be_disabled()
    page.get_by_role("button", name="Start job").click()
    details = page.get_by_role("region", name="Job details")
    expect(details).to_contain_text(name + " · v1")
    expect(details.get_by_role("link", name="Open run")).to_be_visible()


def test_saved_legacy_metric_remains_selected(studio):
    page = studio
    page.get_by_label("Evaluator name").fill("Legacy")
    page.get_by_label("Evaluator type").select_option("python")
    page.get_by_label("Metric version").select_option("token-f1@1")
    with page.expect_response(
        lambda r: r.request.method == "POST" and r.url.endswith("/api/evaluators")
    ) as saved:
        page.get_by_role("button", name="Save v1").click()
    assert saved.value.ok
    expect(page.get_by_role("link", name="Legacy · v1")).to_be_visible()
    page.reload()
    expect(page.get_by_label("Metric version")).to_have_value("token-f1@1")
    expect(page.locator("#metric-hint")).to_contain_text("ignores signs")


def test_invalid_and_duplicate_drafts_stay_editable(studio):
    page = studio
    editor = page.get_by_role("region", name="Evaluator editor")
    save = editor.get_by_role("button", name="Save v1")
    name = page.get_by_label("Evaluator name")
    name.fill("Known")
    save.click()
    page.get_by_role("link", name="New evaluator").click()
    name.fill("known")
    page.get_by_role("combobox", name="Rule", exact=True).select_option("keywords")
    keywords = page.get_by_label("Keywords")
    keywords.fill("Paris\nparis")
    save.click()
    expect(editor.get_by_role("alert")).to_contain_text("keywords must be unique")
    keywords.fill("Paris\nFrance")
    save.click()
    expect(editor.get_by_role("alert")).to_contain_text("Version already exists")
    expect(keywords).to_have_value("Paris\nFrance")
    name.fill("Unique")
    save.click()
    expect(page.get_by_role("link", name="Unique · v1")).to_be_visible()


def test_json_draft_and_unconfigured_ollama(studio):
    page = studio
    sample = page.get_by_role("region", name="Try evaluator")
    test = sample.get_by_role("button", name="Test draft")
    page.get_by_label("Example format").select_option("json")
    sample.get_by_role("textbox", name="Reference").fill('{"id": 9007199254740993}')
    answer = page.get_by_label("Agent answer")
    answer.fill("{")
    test.click()
    expect(sample.get_by_role("alert")).to_contain_text(
        "Agent answer must be valid JSON"
    )
    answer.fill('{"id": 9007199254740992}')
    test.click()
    expect(sample.get_by_role("status")).to_contain_text("Failed · 0%")
    answer.fill('{"id": 9007199254740993}')
    test.click()
    expect(sample.get_by_role("status")).to_contain_text("Passed · 100%")
    page.get_by_label("Evaluator type").select_option("ollama")
    expect(page.get_by_label("Grading rubric")).to_be_editable()
    expect(test).to_be_disabled()
    expect(page.get_by_role("button", name="Save v1")).to_be_disabled()
    page.get_by_label("Evaluator type").select_option("offline")
    expect(test).to_be_enabled()


def test_edit_ollama_rubric_and_recover_missing_model(studio, monkeypatch):
    page = studio
    calls = []

    def grade(self, case, prediction):
        calls.append((self.model, self.rubric, prediction.output))
        return Verdict(passed=False, reason="Missing <country>")

    monkeypatch.setattr(Ollama, "__call__", grade)
    monkeypatch.setenv("OLLAMA_MODELS", "model-a,model-b")
    page.reload()
    page.get_by_label("Evaluator type").select_option("ollama")
    page.get_by_label("Ollama model").select_option("model-b")
    rubric = "Require the city and the country.\nAllow abbreviations."
    page.get_by_label("Grading rubric").fill(rubric)
    page.get_by_role("button", name="Test draft").click()
    sample = page.get_by_role("region", name="Try evaluator")
    expect(sample.get_by_role("status")).to_contain_text("Missing <country>")
    assert calls == [("model-b", rubric, "Paris")]
    page.get_by_label("Evaluator name").fill("Geography")
    page.get_by_role("button", name="Save v1").click()
    expect(page.get_by_role("link", name="Geography · v1")).to_be_visible()
    monkeypatch.setenv("OLLAMA_MODELS", "model-a")
    page.reload()
    expect(page.get_by_label("Grading rubric")).to_have_value(rubric)
    expect(page.get_by_role("button", name="Test draft")).to_be_disabled()
    expect(page.get_by_role("link", name="Use v1 in job")).to_have_count(0)
    page.get_by_label("Ollama model").select_option("model-a")
    expect(page.get_by_role("button", name="Test draft")).to_be_enabled()
    assert len(calls) == 1
