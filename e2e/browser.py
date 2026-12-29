"""Run with python -m pytest e2e/browser.py after installing the Chromium shell."""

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
            page = browser.new_page(base_url=url)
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
            "evaluation": {"safe": version == "after"},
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
        with page.expect_file_chooser() as picker:
            page.get_by_role("button", name="Import sessions").click()
        picker.value.set_files(dataset)
        expect(page.get_by_label("Candidate")).to_have_value("after")
        expect(page.locator("#delta")).to_contain_text("+100 pp")
        with page.expect_worker():
            page.get_by_role("button", name="Estimate uncertainty").click()
        expect(page.locator("#uncertainty")).to_contain_text("[+100 pp, +100 pp]")
        assert all(req.method == "GET" and "/api/" not in req.url for req in requests)
