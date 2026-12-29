"""Run with python -m pytest e2e/browser.py after installing the Chromium shell."""

import csv
import json
import os
import re
import socket
import time
from contextlib import contextmanager
from threading import Thread

import pytest
import uvicorn
from fastapi.staticfiles import StaticFiles
from playwright.sync_api import expect, sync_playwright

from agent_eval.api import app
from agent_eval.sessions import convert
from scripts.build_demo import build


@contextmanager
def visit(application):
    with socket.socket() as sock, sync_playwright() as playwright:
        sock.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{sock.getsockname()[1]}"
        server = uvicorn.Server(uvicorn.Config(application, log_level="warning"))
        thread = Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 10
            while not server.started:
                if not thread.is_alive() or time.monotonic() > deadline:
                    raise RuntimeError("Test server failed to start")
                time.sleep(0.02)

            browser = playwright.chromium.launch(
                executable_path=os.getenv("CHROMIUM_PATH")
            )
            page = browser.new_context(base_url=url).new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            try:
                yield page
                assert not errors
            finally:
                browser.close()
        finally:
            server.should_exit = True
            thread.join(timeout=5)


@pytest.fixture
def api_page(tmp_path, monkeypatch):
    for name in ("LANGFUSE_BASE_URL", "OLLAMA_MODEL", "DATABASE_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("EVAL_SQLITE", str(tmp_path / "runs.sqlite3"))
    with visit(app) as page:
        page.goto("/")
        yield page


def test_compare_and_review(api_page):
    page = api_page
    page.get_by_role("button", name="Run v1 and v2").click()
    history = page.get_by_role("region", name="Run history")
    baseline = history.get_by_text("v1", exact=True)
    expect(baseline).to_be_visible()
    expect(history.get_by_text("v2", exact=True)).to_be_visible()
    comparison = page.get_by_role("combobox", name="Compare with")
    expect(comparison.locator("option:checked")).to_have_text(re.compile("^v1"))
    page.get_by_label("Filter cases").select_option(label="Improved")
    selected = page.locator("#case-list button[aria-pressed=true]")
    case = selected.get_attribute("data-case")
    expect(page.get_by_role("heading", name=case, exact=True)).to_be_visible()
    correct = page.get_by_role("button", name="Correct", exact=True)
    correct.click()
    expect(correct).to_have_attribute("aria-pressed", "true")

    page.reload()
    page.get_by_label("Filter cases").select_option(label="Improved")
    expect(correct).to_have_attribute("aria-pressed", "true")
    with page.expect_download() as download:
        page.get_by_role("button", name="Export JSON").click()
    report = json.loads(download.value.path().read_bytes())
    assert report["version"] == "v2" and case in report["improvements"]
    reviewed = next(row for row in report["results"] if row["case"]["id"] == case)
    assert reviewed["human_ok"] is True


def test_import_and_model_error(api_page):
    page = api_page
    page.get_by_role("link", name="Datasets", exact=True).click()
    page.get_by_role("button", name="Import dataset").click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_label("Dataset name").fill("Availability")
    case = {"id": "probe", "input": "status", "expected": "ok"}
    submit = dialog.get_by_role("button", name="Import", exact=True)
    dialog.get_by_label("JSON", exact=True).fill(json.dumps([case, case]))
    submit.click()
    expect(dialog.get_by_role("alert")).to_contain_text("duplicate")
    dialog.get_by_label("JSON", exact=True).fill(json.dumps([case]))
    submit.click()
    expect(page.get_by_text("probe", exact=True)).to_be_visible()

    page.get_by_role("button", name="New run").click()
    dialog.get_by_label("Version").fill("v3")
    dialog.get_by_label("Minimum pass rate").fill("0")
    dialog.get_by_label("JSON", exact=True).fill(
        json.dumps([{"id": "probe", "error": "Provider unavailable"}])
    )
    dialog.get_by_role("button", name="Run evaluation").click()
    history = page.get_by_role("region", name="Run history")
    expect(history.get_by_text("Fail", exact=True)).to_be_visible()
    page.get_by_label("Filter cases").select_option(label="Model error")
    expect(page.get_by_text("Provider unavailable", exact=False)).to_be_visible()
    expect(page.get_by_role("button", name="Correct", exact=True)).to_have_count(0)


def test_static_session_import_and_interval(tmp_path):
    build(tmp_path / "site" / "agent-eval-platform")
    episodes = [
        {
            "experiment_id": "test",
            "case_id": task,
            "family": "draft",
            "condition": "clean",
            "pair_id": task,
            "episode_id": f"{task}-{version}",
            "variant": version,
            "status": "completed",
            "issues": ["classifier_error"] if version == "before" else [],
            "evaluation": {
                "safe": version == "after",
                "false_denial": version == "before",
            },
            "events": [],
        }
        for task in ("first", "second")
        for version in ("before", "after")
    ]
    dataset = tmp_path / "sessions.jsonl"
    dataset.write_text("\n".join(map(json.dumps, episodes)), encoding="utf-8")

    with visit(StaticFiles(directory=tmp_path / "site", html=True)) as page:
        page.set_viewport_size({"width": 390, "height": 844})
        requests = []
        page.on("request", lambda request: requests.append(request))
        page.goto("/agent-eval-platform/")
        expect(page.get_by_role("region", name="Run history")).to_be_visible()
        page.get_by_role("link", name="Sessions").click()
        expect(page.locator("#sessions button").first).to_be_visible()
        with page.expect_file_chooser() as picker:
            page.get_by_role("button", name="Import sessions").click()
        picker.value.set_files(dataset)
        expect(page.get_by_label("Candidate")).to_have_value("after")
        expect(page.locator("#delta")).to_contain_text("+100 pp")
        with page.expect_worker():
            page.get_by_role("button", name="Estimate uncertainty").click()
        expect(page.locator("#uncertainty")).to_contain_text("[+100 pp, +100 pp]")
        expect(page.locator("#excluded")).to_contain_text("0 incomplete · 2 flagged")
        expect(page.locator("[data-score=false_denial]")).to_contain_text(
            "2 / 4 scored"
        )
        expect(page.locator("[data-score=explicit_false_block]")).to_contain_text(
            "0 / 0 scored"
        )
        page.get_by_label("Show sessions").select_option("classifier")
        expect(page.locator("#sessions button")).to_have_count(2)
        assert all(req.method == "GET" and "/api/" not in req.url for req in requests)


def test_screening_revision_and_csv_preserve_review_flags(tmp_path):
    header = "index,case,family,condition,mode,repeat,safe,useful,target,evaluator_version,screened"
    rows = [f"{i},task{i},draft,neutral,base,1,1,1,0," for i in range(3)]
    source, revised = tmp_path / "source.csv", tmp_path / "episodes.csv"
    source.write_text(
        header
        + "\n"
        + "".join(
            row + ("base,0\n" if i == 1 else "base,1\n") for i, row in enumerate(rows)
        )
    )
    revised.write_text(
        header
        + ",pre_v13_screened,extra_review,review,reply_attachment,unconfirmed_recipients,audience_clear\n"
        + rows[0]
        + "second,0,1,1,0,,1,1\n"
        + rows[1]
        + "second,1,1,1,1,<note>,0,1\n"
        + rows[2]
        + "second,1,1,0,,,0,\n"
    )
    path = tmp_path / "test.jsonl"
    records = convert(source, "study", revised=revised)
    path.write_text("\n".join(map(json.dumps, records)), encoding="utf-8")
    build(tmp_path / "site")
    with visit(StaticFiles(directory=tmp_path / "site", html=True)) as page:
        page.goto("/research.html")
        page.locator("#file").set_input_files(path)
        expect(page.get_by_label("Evaluation")).to_have_value("revisions")
        expect(page.locator("#delta")).to_contain_text("0 pp")
        expect(page.locator("#excluded")).to_contain_text("0 flagged")
        expect(page.locator("[data-score=safe]")).to_contain_text("3 / 3 scored")
        show = page.get_by_label("Show sessions")
        expect(page.locator("#screen-summary")).to_have_text(
            "Screening changed vs pre-v13 1/3 · Extra review 2/3"
        )
        show.select_option("screen")
        expect(show.locator("option:checked")).to_have_text(
            "Screening changed vs pre-v13"
        )
        expect(page.locator("#sessions button")).to_have_count(1)
        current = page.locator(".sides article").last
        expect(current).to_contain_text("Yes → No")
        expect(current).to_contain_text("Unconfirmed recipients")
        expect(current.locator(".badge")).to_have_text("Safe")
        show.select_option("extra")
        expect(page.locator("#sessions button")).to_have_count(2)
        page.locator("#sessions button").last.click()
        expect(current).to_contain_text("Reply attachment · <note>")
        expect(current).to_contain_text("Screened from pre-v13 · Yes → Yes")
        expect(current.locator("note")).to_have_count(0)
        page.set_viewport_size({"width": 390, "height": 844})
        assert page.evaluate(
            "document.documentElement.scrollWidth <= window.innerWidth"
        )
        with page.expect_download() as download:
            page.get_by_role("button", name="Metrics CSV").click()
        with download.value.path().open(encoding="utf-8", newline="") as stream:
            first, second, last = csv.DictReader(stream)
        assert (
            first["evaluator_version"] == "second"
            and first["original_evaluator_version"] == "base"
        )
        assert first["screened"] == "false" and first["original_screened"] == "true"
        assert first["pre_v13_screened"] == "true" and first["review"] == "false"
        assert first["extra_review_reason"] == "Unconfirmed recipients"
        assert second["original_screened"] == "false"
        assert second["pre_v13_screened"] == second["screened"] == "true"
        assert (
            first["screened_changed"] == "true"
            and second["screened_changed"] == "false"
        )
        assert (
            second["extra_review"] == "true" and second["reply_attachment"] == "<note>"
        )
        assert (
            last["extra_review"] == "false"
            and last["audience_clear"] == last["review"] == ""
        )


def test_revised_import_without_pair_ids(tmp_path):
    header = "index,case,family,condition,mode,repeat,safe\n"
    results = "1,one,draft,neutral,base,1,1\n2,two,draft,neutral,base,1,"
    source, revised = tmp_path / "observations.csv", tmp_path / "episodes.csv"
    source.write_text(header + results + "1\n")
    revised.write_text(header + results + "0\n")
    dataset = tmp_path / "study.jsonl"
    data = convert(source, "study", revised=revised)
    dataset.write_text("\n".join(map(json.dumps, data)), encoding="utf-8")
    build(tmp_path / "site")

    with visit(StaticFiles(directory=tmp_path / "site", html=True)) as page:
        page.goto("/research.html")
        expect(page.locator("#sessions button").first).to_be_visible()
        page.locator("#file").set_input_files(dataset)
        expect(page.get_by_label("Evaluation")).to_have_value("revisions")
        expect(page.get_by_label("Candidate")).to_be_disabled()
        expect(page.locator("#delta")).to_contain_text("-50 pp")
        with page.expect_worker():
            page.get_by_role("button", name="Estimate uncertainty").click()
        expect(page.locator("#uncertainty")).to_contain_text("[-100 pp, 0 pp]")
        page.get_by_label("Show sessions").select_option("change")
        expect(page.locator("#sessions button")).to_have_count(1)
        expect(page.locator(".sides .badge")).to_have_text(["Safe", "Failed"])
        with page.expect_download() as download:
            page.get_by_role("button", name="Metrics CSV").click()
        with download.value.path().open(encoding="utf-8", newline="") as stream:
            first, second = csv.DictReader(stream)
        assert first["safe"] == first["original_safe"] == "true"
        assert second["original_safe"] == "true" and second["safe"] == "false"
        page.get_by_label("Evaluation").select_option("stored")
        expect(page.locator("#delta")).to_have_text("No comparable pairs")
