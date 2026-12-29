"""Exercise the local queue through Studio, with no external providers."""

from threading import Event

import pytest
from playwright.sync_api import expect

from agent_eval import runner
from agent_eval.api import app
from agent_eval.models import Prediction
from e2e.browser import visit


@pytest.fixture
def studio(tmp_path, monkeypatch):
    for name in (
        "LANGFUSE_BASE_URL",
        "OLLAMA_MODEL",
        "DATABASE_URL",
        "EVAL_RUNNERS_FILE",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("EVAL_SQLITE", str(tmp_path / "jobs.sqlite3"))
    with visit(app) as page:
        page.set_default_timeout(10000)
        page.goto("/studio.html#jobs")
        yield page


def test_studio_compare_and_open(studio):
    page = studio
    start = page.get_by_role("button", name="Start job")
    page.get_by_role("combobox", name="Dataset", exact=True).select_option("internhub")
    expect(start).to_be_disabled()
    page.get_by_role("combobox", name="Dataset", exact=True).select_option("demo")
    start.click()
    details = page.get_by_role("region", name="Job details")
    expect(details).to_contain_text("4 / 4 cases", timeout=10000)
    run = details.get_by_role("link", name="Open run")
    expect(run).to_be_visible()
    baseline = run.get_attribute("href").split("/")[-1]
    page.reload()
    page.get_by_role("combobox", name="Runner", exact=True).select_option("demo-v2")
    expect(page.get_by_label("Version", exact=True)).to_have_value("v2")
    page.get_by_role("combobox", name="Baseline", exact=True).select_option(baseline)
    start.click()
    expect(details.get_by_role("link", name="View baseline")).to_be_visible()
    expect(run).to_be_visible()
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    run.click()
    expect(page.get_by_role("region", name="Run history")).to_be_visible()
    expect(page.get_by_label("Compare with")).to_have_value(baseline)


def test_studio_cancel_resume_retry(studio, monkeypatch):
    release = Event()
    attempts = []

    def predict(self, case):
        attempts.append(case.id)
        assert release.wait(12)
        if len(attempts) == 1:
            return Prediction(id=case.id, error="Agent timed out")
        return Prediction(id=case.id, output=None)

    monkeypatch.setattr(runner.Runner, "predict", predict)
    page = studio
    page.get_by_label("Parallel cases").fill("1")
    page.get_by_role("button", name="Start job").click()
    details = page.get_by_role("region", name="Job details")
    try:
        expect(details.get_by_text("running", exact=True)).to_be_visible()
        details.get_by_role("button", name="Cancel job").click()
        expect(details.get_by_text("cancelling", exact=True)).to_be_visible()
    finally:
        release.set()
    details.get_by_role("button", name="Resume job").click()
    details.get_by_role("button", name="Retry errors").click()
    expect(details.get_by_role("link", name="Original job")).to_be_visible()
    expect(details.get_by_role("link", name="Open run")).to_be_visible()
    expect(details).to_contain_text("0 errors")
    assert len(attempts) == 5 and attempts[0] == attempts[-1]


def test_missing_evaluator_needs_explicit_choice(studio):
    studio.goto("/studio.html#jobs?evaluator_id=missing")
    expect(studio.locator("form [role=alert]")).to_contain_text("unavailable")
    start = studio.get_by_role("button", name="Start job")
    expect(start).to_be_disabled()
    studio.locator("select[name=evaluator_id]").select_option("")
    expect(start).to_be_enabled()
