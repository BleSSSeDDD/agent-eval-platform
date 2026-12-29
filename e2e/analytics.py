"""Studio analytics against a temporary store and Chromium only."""

import json

import pytest
from playwright.sync_api import expect

from agent_eval.api import app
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
    monkeypatch.setenv("EVAL_SQLITE", str(tmp_path / "analytics.sqlite3"))
    with visit(app) as page:
        page.set_default_timeout(10000)
        yield page


def test_baseline_chart_navigation_and_export(studio):
    page = studio
    page.goto("/studio.html#analytics")
    expect(page.get_by_text("Compare your first two runs")).to_be_visible()
    ids = []
    for version in ("v1", "v2", "v2"):
        run = page.request.post(
            "/api/runs", data={"version": version, "dataset_id": "demo"}
        )
        ids.append(run.json()["id"])
    page.reload()
    baseline = page.get_by_role("combobox", name="Baseline", exact=True)
    expect(baseline).to_have_value(ids[0])
    metric = page.get_by_role("button", name="Pass rate", exact=True)
    expect(metric).to_contain_text("+50 pp")
    page.get_by_role("button", name="Cost", exact=True).click()
    expect(page.locator(".plot")).to_contain_text("Include cost_usd")
    page.get_by_role("button", name="Latency p95").click()
    targets = page.locator(".plot [data-point]")
    expect(targets).to_have_count(3)
    targets.first.click()
    expect(metric).to_contain_text("Baseline")
    targets.first.press("ArrowRight")
    expect(page.get_by_label("Inspect run")).to_have_value("1")
    expect(metric).to_contain_text("+50 pp")
    baseline.select_option(ids[1])
    expect(page.locator(".runs tr").last).to_contain_text("−50 pp")
    with page.expect_download() as download:
        page.get_by_role("button", name="Export page JSON").click()
    data = json.loads(download.value.path().read_bytes())
    assert data["baseline"]["id"] == ids[1] and data["total"] == 3
    assert data["runs"][0]["changes"]["regressions"] == 2
    assert data["versions"][0]["count"] == 2
    page.set_viewport_size({"width": 390, "height": 844})
    targets.first.click()
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    page.get_by_role("link", name="2 regressed").click()
    expect(page.get_by_label("Compare with")).to_have_value(ids[1])
    expect(page.get_by_label("Filter cases")).to_have_value("Regression")


def test_filters_gaps_and_paging(studio):
    page = studio
    dataset = page.request.post(
        "/api/datasets",
        data={
            "name": "Measurements",
            "cases": [{"id": "a", "input": 0, "expected": 1}],
        },
    ).json()["id"]
    ids = []
    for i in range(13):
        usage = (
            {}
            if i == 6
            else {"input_tokens": i, "output_tokens": 0, "cost_usd": i * 0.001}
        )
        run = page.request.post(
            "/api/runs",
            data={
                "dataset_id": dataset,
                "version": "<candidate>",
                "predictions": [{"id": "a", "output": 1, **usage}],
            },
        )
        ids.append(run.json()["id"])
    page.request.post("/api/runs", data={"dataset_id": "demo", "version": "v2"})
    page.goto("/studio.html#analytics?baseline_id=" + ids[0])
    expect(page.locator("[name=dataset_id]")).to_have_value(dataset)
    expect(page.locator(".runs tbody tr")).to_have_count(12)
    page.get_by_role("button", name="Total tokens").click()
    expect(page.locator(".plot .series")).to_have_count(2)
    expect(page.locator(".plot .missing")).to_have_count(1)
    page.get_by_label("Inspect run").select_option("5")
    expect(page.locator("[data-metric=tokens] strong")).to_have_text("—")
    page.get_by_role("button", name="Older").click()
    expect(page.locator(".runs tbody tr")).to_have_count(1)
    expect(page.locator("[data-metric=tokens] strong")).to_have_text("0")
    page.get_by_role("button", name="Newer").click()
    expect(page.locator(".runs tbody tr")).to_have_count(12)
    page.locator("[name=dataset_id]").select_option("demo")
    expect(page.locator(".runs tbody tr")).to_have_count(1)
    expect(page.locator(".runs")).to_contain_text("v2")
    page.goto("/studio.html#analytics?baseline_id=missing")
    expect(page.get_by_role("alert")).to_contain_text("Baseline run not found")
    page.get_by_role("link", name="Clear filters").click()
    expect(page.locator(".runs")).to_be_visible()
