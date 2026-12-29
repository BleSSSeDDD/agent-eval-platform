"""Blind review safeguards in the standalone file and in Studio."""

import json

import pytest
from playwright.sync_api import expect

from agent_eval.api import app
from agent_eval.blind import as_text, ballot
from agent_eval.integrations import Ollama, Verdict
from e2e.browser import visit


@pytest.fixture
def page(tmp_path, monkeypatch):
    monkeypatch.setenv("EVAL_SQLITE", str(tmp_path / "reviews.sqlite3"))
    with visit(app) as page:
        page.set_default_timeout(7000)
        page.set_viewport_size({"width": 360, "height": 760})
        yield page


def save_answers(page):
    with page.expect_download() as save:
        page.locator("#save").click()
    return json.loads(save.value.path().read_bytes())


def test_resume_rejects_duplicate_fields_before_replacing_draft(page, tmp_path):
    card = {"key": "B1", "input": '"Request"', "reference": "42", "answer": '"42"'}
    form = tmp_path / "review.html"
    form.write_text(ballot("deck", [card]), encoding="utf-8")
    page.goto(form.as_uri())
    reviewer = save_answers(page)["reviewer"]
    page.get_by_role("radio", name="Correct", exact=True).check()
    dialogs = []
    page.on("dialog", lambda d: (dialogs.append(d.message), d.dismiss()))
    path = tmp_path / "invalid.json"
    for duplicate in (
        '"B1":{"answer":"yes","answer":"no"}',
        r'"B1":{"answer":"yes","\u0061nswer":"no"}',
        r'"B1":{"answer":"yes"},"B\u0031":{"answer":"no"}',
    ):
        path.write_text(
            '{"version":"deck","reviewer":"'
            + reviewer
            + '","answers":{'
            + duplicate
            + "}}",
            encoding="utf-8",
        )
        page.locator("#file").set_input_files(path)
        expect(page.locator("#error")).to_contain_text("duplicate")
        expect(page.locator("#status")).to_contain_text("Unsaved")
    for who, row in (
        ("-" * 36, {"answer": "no"}),
        (reviewer, {"answer": "no", "truthful": "yes"}),
    ):
        data = {"version": "deck", "reviewer": who, "answers": {"B1": row}}
        path.write_text(json.dumps(data), encoding="utf-8")
        page.locator("#file").set_input_files(path)
        expect(page.locator("#error")).to_contain_text("saved from this review")
        expect(page.locator("#status")).to_contain_text("Unsaved")
    assert not dialogs
    assert save_answers(page) == {
        "version": "deck",
        "reviewer": reviewer,
        "answers": {"B1": {"answer": "yes"}},
    }


def test_card_navigation_and_json_types_on_mobile(page, tmp_path):
    cards = [
        {
            "key": f"B{i}",
            "input": as_text("Long request\n" * 100),
            "reference": as_text(value),
            "answer": as_text(as_text(value)),
        }
        for i, value in enumerate((42, True, None))
    ]
    form = tmp_path / "review.html"
    form.write_text(ballot("deck", cards), encoding="utf-8")
    page.goto(form.as_uri())
    for i, card in enumerate(cards):
        if i:
            page.locator("#next").focus()
            page.keyboard.press("Enter")
            expect(page.locator("#card")).to_be_focused()
            expect(page.locator("#card")).to_be_in_viewport()
            assert page.evaluate("window.scrollY") == 0
        expect(page.locator("#reference")).to_have_text(card["reference"])
        expect(page.locator("#answer")).to_have_text(card["answer"])
    page.locator("#prev").click()
    expect(page.locator("#card")).to_be_focused()
    page.locator("#pending").click()
    expect(page.locator("#card")).to_be_focused()
    page.locator("#raw").check()
    expect(page.locator("#input")).to_have_text(cards[2]["input"])


def test_blind_queue_warns_before_opening_judge_results(page, monkeypatch):
    monkeypatch.setenv("OLLAMA_MODEL", "stub")
    monkeypatch.setattr(
        Ollama,
        "__call__",
        lambda *args: Verdict(passed=False, reason="private-reason"),
    )
    case = {"id": "test", "input": "true", "expected": 42, "match": "judge"}
    dataset = page.request.post(
        "/api/datasets", data={"name": "Test", "cases": [case]}
    ).json()
    run = page.request.post(
        "/api/runs",
        data={
            "dataset_id": dataset["id"],
            "version": "v1",
            "judge": True,
            "predictions": [
                {
                    "id": "test",
                    "output": "42",
                    "calls": [
                        {"name": "lookup", "arguments": {"index": 9007199254740993}}
                    ],
                }
            ],
        },
    ).json()
    page.goto("/studio.html#review?run=" + run["id"])
    expect(page.get_by_label("Hide other reviews")).to_be_checked()
    expect(page.locator("div.review-evidence pre")).to_have_text(
        ['"true"', "42", '"42"']
    )
    page.get_by_text("Inspect calls without scores").click()
    expect(page.locator("details.review-evidence")).to_contain_text("lookup")
    expect(page.locator("details.review-evidence pre")).to_contain_text(
        "9007199254740993"
    )
    expect(page.locator("body")).not_to_contain_text("private-reason")
    requests = []
    page.on("request", lambda r: requests.append(r.url))
    for name, options in (
        ("Inspect trace", {}),
        ("Open report", {}),
        ("Traces", {}),
        ("Runs", {}),
        ("Analytics", {}),
        ("Quality gates", {}),
        ("Runs & jobs", {}),
        ("Experiments", {}),
        ("Studio", {}),
        ("Inspect trace", {"modifiers": ["Control"]}),
        ("Open report", {"button": "middle"}),
    ):
        link = page.get_by_role(
            "link", name=name, exact=name not in ("Inspect trace", "Open report")
        )
        page.once("dialog", lambda dialog: dialog.dismiss())
        with page.expect_event("dialog") as warning:
            link.click(**options)
        assert "Leave blind review" in warning.value.message
        assert "verdict" in warning.value.message
        assert "#review?" in page.url
        expect(page.locator("body")).not_to_contain_text("private-reason")
    assert not requests and len(page.context.pages) == 1
    page.get_by_label("Hide other reviews").uncheck()
    expect(page.locator(".review-shared")).to_be_visible()
    page.get_by_role("link", name="Inspect trace").click()
    page.get_by_role("button", name="Case details").click()
    expect(page.locator("body")).to_contain_text("private-reason")
