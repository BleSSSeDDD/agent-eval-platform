"""Exercise editor, revision, report and CLI parity through Studio."""

import json

import pytest
from playwright.sync_api import expect

from agent_eval.api import app
from agent_eval.quality import main
from e2e.browser import visit


@pytest.fixture
def studio(tmp_path, monkeypatch):
    monkeypatch.setenv("EVAL_SQLITE", str(tmp_path / "gates.sqlite3"))
    with visit(app) as page:
        page.set_default_timeout(7000)
        yield page


def demo(page, version):
    return page.request.post(
        "/api/runs", data={"dataset_id": "demo", "version": version}
    ).json()["id"]


def test_gate_downloads_match_cli_and_saved_versions(studio, tmp_path):
    page = studio
    base, candidate = demo(page, "v2"), demo(page, "v1")
    page.goto(f"/studio.html#ci?run={candidate}&baseline={base}")
    result = page.get_by_role("region", name="Gate decision")
    expect(result.get_by_role("heading")).to_have_text("Decision Fail")
    expect(result.get_by_text("2 regressed")).to_be_visible()
    page.get_by_label("Policy name").fill("Deploy <test>")
    page.get_by_label("Min · Pass rate").fill("50")
    page.get_by_label("Max · Regressions").fill("2")
    page.get_by_label("Max drop · Pass rate").fill("50")
    page.get_by_role("button", name="Save policy").click()
    expect(result.get_by_role("heading")).to_have_text("Decision Pass")
    expect(result).to_contain_text("Deploy <test> · v1")
    revision = page.get_by_label("Policy version")
    first = revision.input_value()
    page.get_by_text("Run in CI").click()
    exports = {}
    for key in ["candidate", "baseline", "policy", "decision"]:
        with page.expect_download() as downloaded:
            page.get_by_role("button", name=f"{key} JSON").click()
        exports[key] = downloaded.value.path()
    decision = json.loads(exports.pop("decision").read_bytes())
    args = [arg for key, path in exports.items() for arg in ("--" + key, str(path))]
    output = tmp_path / "cli-decision.json"
    assert main([*args, "--json", str(output)]) == 0
    assert json.loads(output.read_bytes()) == decision
    page.get_by_label("Max · Cost").fill("0")
    expect(result).to_contain_text("Check the selected run")
    page.get_by_role("button", name="Save v2").click()
    expect(result).to_contain_text("Record cost_usd")
    expect(result.get_by_role("heading")).to_have_text("Decision Fail")
    assert revision.input_value() != first
    revision.select_option(first)
    page.get_by_role("button", name="Check run").click()
    expect(result).to_contain_text("Deploy <test> · v1")
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    result.get_by_role("link", name="2 regressed").click()
    expect(page.get_by_label("Compare with")).to_have_value(base)
    expect(page.get_by_label("Filter cases")).to_have_value("Regression")


def test_no_runs_no_baseline_and_invalid_links(studio):
    page = studio
    page.goto("/studio.html#ci")
    expect(page.get_by_role("heading", name="No completed runs")).to_be_visible()
    for key in ["min_pass", "min_coverage", "max_errors"]:
        page.locator(f"[name={key}]").fill("")
    page.get_by_role("button", name="Save policy").click()
    expect(page.get_by_role("alert")).to_contain_text("at least one")
    base, candidate = demo(page, "v1"), demo(page, "v2")
    page.goto(f"/studio.html#ci?run={candidate}&baseline=")
    baseline = page.get_by_role("combobox", name="Baseline", exact=True)
    expect(baseline).to_have_value("")
    page.get_by_label("Max · Regressions").fill("0")
    page.get_by_role("button", name="Check run").click()
    result = page.get_by_role("region", name="Gate decision")
    expect(result).to_contain_text("Select a baseline run")
    baseline.select_option(base)
    page.get_by_role("button", name="Check run").click()
    expect(result.get_by_role("heading")).to_have_text("Decision Pass")
    page.goto(f"/studio.html#ci?run={candidate}&baseline={candidate}")
    expect(page.get_by_role("alert")).to_contain_text("unavailable")
    page.get_by_role("link", name="Clear selection").click()
    expect(page.get_by_role("combobox", name="Candidate", exact=True)).to_have_value(
        candidate
    )


def test_unchanged_two_thirds_limit_survives_editor_and_reload(studio):
    page = studio
    dataset = page.request.post(
        "/api/datasets",
        data={
            "name": "Fractional rate",
            "cases": [{"id": str(i), "input": i, "expected": 1} for i in range(3)],
        },
    ).json()
    run = page.request.post(
        "/api/runs",
        data={
            "version": "fraction",
            "dataset_id": dataset["id"],
            "predictions": [{"id": str(i), "output": int(i < 2)} for i in range(3)],
        },
    ).json()
    page.request.post(
        "/api/quality/policies",
        data={"name": "Boundary", "limits": {"min_pass": 2 / 3}},
    )
    page.goto(f"/studio.html#ci?run={run['id']}")
    result = page.get_by_role("region", name="Gate decision")
    expect(result.get_by_role("heading")).to_have_text("Decision Pass")
    expect(page.get_by_label("Min · Pass rate")).to_have_value("66.66666666666666")
    page.get_by_label("Max · Errors").fill("0")
    page.get_by_role("button", name="Save v2").click()
    expect(result).to_contain_text("Boundary · v2")
    expect(result.get_by_role("heading")).to_have_text("Decision Pass")
    revision = page.request.get("/api/quality/policies").json()[0]
    assert revision["limits"]["min_pass"] == 2 / 3
    assert "policy=" + revision["id"] in page.url
    page.reload()
    expect(result.get_by_role("heading")).to_have_text("Decision Pass")
    page.get_by_label("Min · Pass rate").fill("66.66666666666667")
    page.get_by_role("button", name="Check run").click()
    expect(result.get_by_role("heading")).to_have_text("Decision Fail")
    expect(result).to_contain_text("66.66666666666666% · limit ≥ 66.66666666666667%")
