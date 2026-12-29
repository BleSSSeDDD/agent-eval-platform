"""Browser regressions for run links, exact JSON inputs and concurrent review."""

import json

from playwright.sync_api import expect

from agent_eval.integrations import Ollama, Verdict

pytest_plugins = ("e2e.browser",)


def test_judge_alignment_tracks_disagreements_in_both_directions(api_page, monkeypatch):
    page = api_page
    monkeypatch.setenv("OLLAMA_MODEL", "fake")
    monkeypatch.setattr(
        Ollama,
        "__call__",
        lambda self, case, prediction: Verdict(
            passed=prediction.output, reason="test verdict"
        ),
    )
    cases = [
        {"id": name, "input": "?", "expected": True, "match": "judge"}
        for name in ("fp", "fn", "tp")
    ]
    dataset = page.request.post(
        "/api/datasets", data={"name": "Test", "cases": cases}
    ).json()
    run = page.request.post(
        "/api/runs",
        data={
            "dataset_id": dataset["id"],
            "version": "demo",
            "judge": True,
            "predictions": [{"id": c["id"], "output": c["id"] != "fn"} for c in cases],
        },
    ).json()
    path = "/api/runs/" + run["id"] + "/labels/"
    for key in ("fp", "fn", "tp"):
        assert page.request.patch(path + key, data={"human_ok": key != "fp"}).ok
    page.goto("/#runs/" + run["id"])
    page.reload()
    page.locator("summary", has_text="Human agreement").click()
    summary = page.locator("#calibration")
    expect(summary).to_contain_text("3 paired")
    expect(summary.locator("tbody tr").first).to_contain_text("50%")
    expect(summary.locator("tbody tr").last).to_contain_text("0 / 1")
    for label, key in (("False pass", "fp"), ("False fail", "fn")):
        summary.get_by_role("button", name=label).click()
        expect(page.get_by_label("Filter cases")).to_have_value(label)
        expect(page.locator("#case-list button")).to_have_count(1)
        expect(page.locator("#details h2")).to_have_text(key)
    page.locator('[data-label="false"]').click()
    expect(page.locator("#details")).to_contain_text("No matching cases")
    expect(summary.get_by_role("button", name="False fail")).to_have_count(0)


def add_run(page, size=60):
    cases = [
        {"id": f"case{i}", "input": "status", "expected": "ok"} for i in range(size)
    ]
    items = [{"id": row["id"], "output": "ok"} for row in cases]
    data = page.request.post(
        "/api/datasets", data={"name": "Batch", "cases": cases}
    ).json()
    payload = {"version": "original", "dataset_id": data["id"], "predictions": items}
    first = page.request.post("/api/runs", data=payload).json()
    items[-1]["output"] = "wrong"
    payload.update(version="candidate", baseline_id=first["id"], min_pass=0.5)
    return page.request.post("/api/runs", data=payload).json()


def test_link_and_case_navigation(api_page):
    page = api_page
    run = add_run(page)
    page.goto("/#runs/old-link")
    expect(page.get_by_role("alert")).to_contain_text("not found")
    expect(page.locator("#export")).to_have_count(0)
    page.goto("/#runs/" + run["id"])
    expect(page.get_by_text("Fail · 1 regression")).to_be_visible()
    expect(page.locator("#case-list button")).to_have_count(50)
    page.get_by_label("Next cases").click()
    expect(page.locator("#details h2")).to_have_text("case59")
    page.get_by_label("Filter cases").select_option("Regression")
    expect(page.locator("#case-list button")).to_have_count(1)
    page.reload()
    expect(page.locator("#details h2")).to_have_text("case59")
    expect(page.get_by_label("Filter cases")).to_have_value("Regression")
    page.get_by_label("Compare with").select_option("")
    expect(page.get_by_label("Filter cases")).to_have_value("All")
    page.get_by_label("Find case").fill("case36")
    expect(page.locator("#details h2")).to_have_text("case36")
    page.reload()
    expect(page.get_by_label("Find case")).to_have_value("case36")
    page.get_by_label("Find run").fill("original")
    expect(page.locator("[data-run]")).to_have_count(1)


def test_review_during_pending_save(api_page):
    page = api_page
    run = add_run(page)
    page.goto("/#runs/" + run["id"])
    page.locator('[data-case="case46"]').click()
    before = page.locator("#case-list").evaluate("el => el.scrollTop")
    held = []
    calls = []
    page.on(
        "request", lambda req: calls.append(req.method) if "/api/" in req.url else None
    )
    page.route("**/labels/case46", lambda route: held.append(route))
    with page.expect_request("**/labels/case46"):
        page.get_by_role("button", name="Correct", exact=True).click()
    expect(page.locator("#export")).to_be_disabled()
    page.locator('[data-case="case47"]').click()
    incorrect = page.get_by_role("button", name="Incorrect", exact=True)
    incorrect.click()
    held[0].continue_()
    expect(incorrect).to_have_attribute("aria-pressed", "true")
    expect(page.locator("#progress")).to_have_text("2 / 60 reviewed")
    expect(page.locator("#export")).to_be_enabled()
    assert calls == ["PATCH", "PATCH"]
    assert page.locator("#case-list").evaluate("el => el.scrollTop") >= before > 0
    with page.expect_download() as downloaded:
        page.locator("#export").click()
    report = json.loads(downloaded.value.path().read_bytes())
    assert report["results"][46]["human_ok"] is True
    assert report["results"][47]["human_ok"] is False


def test_exact_numbers_and_gate(api_page):
    page = api_page
    page.get_by_role("link", name="Datasets", exact=True).click()
    page.get_by_role("button", name="Import dataset").click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_label("Dataset name").fill("Numbers")
    items = [{"id": f"r{i}", "input": "id", "expected": 1} for i in range(125)]
    items[0]["expected"] = 9007199254740993
    items[1]["expected"] = 1.0
    dialog.get_by_label("JSON", exact=True).fill(json.dumps(items))
    dialog.get_by_role("button", name="Import", exact=True).click()
    expect(page.locator("#dataset option:checked")).to_contain_text("Numbers")
    with page.expect_download() as template:
        page.get_by_role("button", name="Predictions template").click()
    predictions = json.loads(template.value.path().read_bytes())
    for item in predictions:
        item["output"] = 1
    predictions[0]["output"] = 9007199254740992
    page.get_by_role("button", name="New run").click()
    dialog.get_by_label("Version").fill("v3")
    dialog.get_by_label("Minimum pass rate").fill("98.4")
    dialog.get_by_label("JSON", exact=True).fill(json.dumps(predictions))
    dialog.get_by_role("button", name="Run evaluation").click()
    expect(page.locator("#details")).to_contain_text("9007199254740993")
    with page.expect_download() as downloaded:
        page.locator("#export").click()
    report = json.loads(downloaded.value.path().read_bytes())
    assert report["passed"] == 123 and report["gate_passed"]
    assert report["results"][0]["case"]["expected"] == 9007199254740993
    assert isinstance(report["results"][1]["case"]["expected"], float)


def test_pending_label_does_not_skip_first_unseen_case(api_page):
    page = api_page
    run = add_run(page, size=123)
    page.goto("/#runs/" + run["id"] + "?filter=Unlabelled")
    expect(page.get_by_text("Fail · 1 regression")).to_be_visible()
    held = []
    page.route("**/labels/case0", lambda route: held.append(route))
    with page.expect_request("**/labels/case0"):
        page.get_by_role("button", name="Correct", exact=True).click()
    expect(page.locator("#export")).to_be_disabled()
    page.get_by_label("Next cases").click()
    held[0].continue_()
    expect(page.locator("#case-list button").first).to_have_attribute(
        "data-case", "case50"
    )
    expect(page.locator("#progress")).to_have_text("1 / 123 reviewed")
