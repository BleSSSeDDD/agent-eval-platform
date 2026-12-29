"""Trace selection, tree navigation, and legacy evidence in Chromium."""

import re

import pytest
from playwright.sync_api import expect

from agent_eval.api import app
from e2e.browser import visit


@pytest.fixture
def browser(tmp_path, monkeypatch):
    for key in (
        "DATABASE_URL",
        "EVAL_RUNNERS_FILE",
        "OLLAMA_MODEL",
        "LANGFUSE_BASE_URL",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("EVAL_SQLITE", str(tmp_path / "traces.sqlite3"))
    with visit(app) as page:
        page.set_default_timeout(7000)
        yield page


def test_demo_trace_from_report_and_case_search(browser):
    page = browser
    report = page.request.post(
        "/api/runs", data={"dataset_id": "demo", "version": "v1"}
    ).json()
    key = report["id"]
    requests = []
    page.on("request", lambda r: requests.append(r.url))
    page.goto(f"/studio.html#traces?run={key}&case=by-city")
    expect(page.get_by_role("heading", name="by-city")).to_be_visible()
    inspector = page.get_by_role("region", name="Inspector")
    expect(inspector).to_contain_text("Arguments differ")
    expect(inspector).to_contain_text('"city": "Samara"')
    expect(inspector).to_contain_text("go-1")
    assert all("/api/runs/" not in url for url in requests)
    expect(page.locator(".trace-lane")).to_have_count(5)
    page.get_by_role("button", name="Collapse Find vacancies").click()
    expect(page.locator(".trace-lane")).to_have_count(4)
    expect(inspector).to_contain_text("Find vacancies")
    page.get_by_role("button", name="Expand Find vacancies").click()
    page.get_by_role("button", name=re.compile("^Tool · details")).click()
    expect(inspector).to_contain_text("Beacon")
    page.get_by_role("button", name="Case details").click()
    expect(inspector).to_contain_text("Output differs")
    expect(inspector).to_contain_text("Orbit")
    page.get_by_role("combobox", name="Case", exact=True).select_option("no-match")
    expect(page).to_have_url(re.compile("case=no-match"))
    page.get_by_role("searchbox").fill("by-skill")
    page.get_by_role("button", name="Find", exact=True).click()
    expect(page.get_by_role("heading", name="by-skill")).to_be_visible()
    page.get_by_role("combobox", name="Status").select_option("failed")
    expect(page.get_by_role("heading", name="No matching cases")).to_be_visible()
    page.get_by_role("link", name="Show all cases").click()
    expect(page.locator(".trace-overview")).to_be_visible()
    page.get_by_role("link", name="Open report").click()
    expect(page.get_by_role("region", name="Run history")).to_be_visible()


def test_mobile_legacy_pagination_and_llm_error(browser):
    page = browser
    page.set_viewport_size({"width": 390, "height": 844})
    cases = [{"id": f"id-{n}", "input": 0, "expected": 1} for n in range(31)]
    data = page.request.post(
        "/api/datasets", data={"name": "Test", "cases": cases}
    ).json()
    predictions = [{"id": c["id"], "output": 1} for c in cases]
    predictions[0].update(
        calls=[{"name": "legacy", "arguments": {"text": "<img src=private>"}}],
        call_latencies_ms=[12.5],
    )
    predictions[-1] = {
        "id": "id-30",
        "error": "Agent failed",
        "spans": [
            {
                "id": "test",
                "name": "Generate",
                "kind": "llm",
                "model": "offline",
                "start_ms": 2,
                "end_ms": 8,
                "error": "timeout",
                "input_tokens": 42,
                "cost_usd": 0,
            }
        ],
    }
    res = page.request.post(
        "/api/runs",
        data={
            "dataset_id": data["id"],
            "version": "import",
            "predictions": predictions,
        },
    )
    assert res.ok
    page.goto("/studio.html#traces?run=" + res.json()["id"])
    inspector = page.get_by_role("region", name="Inspector")
    expect(inspector).to_contain_text("12.5 ms")
    expect(inspector).to_contain_text("Not captured")
    expect(inspector).to_contain_text("<img src=private>")
    expect(page.locator(".trace-lane, .trace-inspect img")).to_have_count(0)
    expect(page.get_by_role("region", name="Operations")).to_contain_text(
        "No spans recorded"
    )
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    page.get_by_role("button", name="Next page").click()
    expect(inspector).to_contain_text("LLM error · timeout")
    expect(inspector).to_contain_text("Model · offline")
    expect(inspector).to_contain_text("42")
    expect(page).to_have_url(re.compile("case=id-30"))
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    page.reload()
    expect(inspector).to_contain_text("LLM error")
    page.get_by_role("button", name="Previous page").click()
    expect(inspector).to_contain_text("legacy")
