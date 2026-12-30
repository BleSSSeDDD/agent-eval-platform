"""Independent review across the run API, offline form and organizer's page."""

import json
import os
from urllib.parse import urljoin
from zipfile import ZipFile

from fastapi.staticfiles import StaticFiles
from playwright.sync_api import expect, sync_playwright

from agent_eval.api import app
from agent_eval.integrations import Ollama, Verdict
from agent_eval.nir_review import truth_ballot
from e2e.browser import visit
from scripts.build_demo import build
from scripts.build_validation import build as build_validation


def answers(page, form, output, votes):
    offline = page.context.new_page()
    requests = []
    offline.on("request", lambda r: requests.append(r.url))
    offline.goto(form.as_uri())
    expect(offline.locator("#guide")).to_have_text("Check the output.")
    expect(offline.locator("#progress")).to_have_text("0 / 3 answered")
    offline.set_viewport_size({"width": 390, "height": 844})
    assert offline.evaluate("document.documentElement.scrollWidth <= innerWidth")
    for i, answer in enumerate(votes):
        if i:
            offline.get_by_role("button", name="Next case").click()
        offline.get_by_role("radio", name=answer, exact=True).check()
    expect(offline.locator("#progress")).to_have_text("3 / 3 answered")
    with offline.expect_download() as save:
        offline.get_by_role("button", name="Save answers").click()
    save.value.save_as(output)
    offline.reload()
    offline.locator("#file").set_input_files(output)
    expect(offline.locator("#progress")).to_have_text("3 / 3 answered")
    expect(offline.get_by_role("radio", name=votes[0], exact=True)).to_be_checked()
    assert not [url for url in requests if url.startswith("http")]
    offline.close()


def load_files(page, key, first, second=None):
    page.locator("#upload").click()
    page.locator("#key").set_input_files(key)
    page.locator("#first").set_input_files(first)
    if second:
        page.locator("#second").set_input_files(second)
    page.locator("#compare").click()


def test_from_run_to_two_offline_reviews(tmp_path, monkeypatch):
    monkeypatch.setenv("EVAL_SQLITE", str(tmp_path / "local.db"))
    monkeypatch.setenv("OLLAMA_MODEL", "mock-model")
    monkeypatch.setattr(
        Ollama,
        "__call__",
        lambda self, case, prediction: Verdict(passed=True, reason="reason-private"),
    )
    with visit(app) as page:
        page.set_default_timeout(7000)
        cases = [
            {
                "id": f"item-{i}",
                "input": f"question {i}",
                "expected": "yes",
                "match": "judge",
            }
            for i in range(3)
        ]
        data = page.request.post(
            "/api/datasets", data={"name": "Test", "cases": cases}
        ).json()
        run = page.request.post(
            "/api/runs",
            data={
                "dataset_id": data["id"],
                "version": "judge-test",
                "judge": True,
                "predictions": [
                    {"id": c["id"], "output": "<img src=x>"} for c in cases
                ],
            },
        ).json()
        page.goto("/studio.html#review?run=" + run["id"])
        page.get_by_text("Independent review", exact=True).click()
        page.get_by_label("Review guidance").fill("Check the output.")
        with page.expect_download() as kit:
            page.get_by_role("button", name="Download review kit").click()
        with ZipFile(kit.value.path()) as bundle:
            bundle.extract("review.html", tmp_path)
            bundle.extract("organizer.json", tmp_path)
        form, key = tmp_path / "review.html", tmp_path / "organizer.json"
        a, b = tmp_path / "a.json", tmp_path / "b.json"
        answers(page, form, a, ["Correct", "Incorrect", "Correct"])
        answers(page, form, b, ["Correct", "Incorrect", "Incorrect"])
        page.get_by_role("link", name="Compare answers").click()
        expect(page.locator("#rows table")).to_be_visible()
        expect(page.locator("#sample")).to_be_hidden()
        requests = []
        page.on("request", lambda req: requests.append(req.url))
        load_files(page, key, a, a)
        expect(page.locator("#issue")).to_contain_text("same reviewer")
        page.locator("#second").set_input_files(b)
        page.locator("#compare").click()
        expect(page.locator("#subtitle")).to_contain_text("mock-model")
        expect(page.locator("#coverage")).to_contain_text("2 / 3 paired")
        expect(page.locator("#agreement")).to_contain_text("Disputed · 1")
        page.get_by_role("button", name="False positive · 1", exact=True).click()
        expect(page.locator("#rows tbody tr")).to_have_count(1)
        expect(page.locator("#rows tbody")).to_contain_text("B0002")
        original = json.loads(key.read_bytes())["items"][1]["case"]
        expect(page.locator("#rows tbody")).to_contain_text(original)
        page.locator("#find").fill(original)
        expect(page.locator("#rows tbody tr")).to_have_count(1)
        page.set_viewport_size({"width": 390, "height": 844})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        with page.expect_download() as exported:
            page.locator("#download").click()
        report = json.loads(exported.value.path().read_bytes())
        assert original not in json.dumps(report)
        assert report["reports"][0]["tnr"]["rate"] == 0
        assert report["reports"][0]["counts"]["fp"] == 1
        third = tmp_path / "c.json"
        answers(page, form, third, ["Incorrect", "Correct", "Incorrect"])
        page.locator("#upload").click()
        page.locator("dialog summary").click()
        for field, path in (
            ("key", key),
            ("first", a),
            ("second", b),
            ("third", third),
        ):
            page.locator("#" + field).set_input_files(path)
        page.locator("#compare").click()
        expect(page.locator("#coverage")).to_contain_text("3 / 3 paired")
        expect(page.locator("#agreement")).to_contain_text(
            "Resolved by a third reviewer · 1"
        )
        expect(page.locator("#agreement")).to_contain_text("2 / 3 definite pairs")
        expect(page.locator("#rows")).to_contain_text("Tiebreaker · No")
        assert all(url == urljoin(page.url, "mark.svg") for url in requests), requests
        saved = page.request.get("/api/runs/" + run["id"]).json()
        assert all(r["human_ok"] is None for r in saved["results"])


def test_compare_judges_offline_with_one_pair_of_reviews(tmp_path, monkeypatch):
    monkeypatch.setenv("EVAL_SQLITE", str(tmp_path / "compare.db"))
    monkeypatch.setenv("OLLAMA_MODEL", "judge")
    cases = [
        {"id": f"private-{i}", "input": f"Question {i}", "expected": i}
        for i in range(3)
    ]
    with visit(app) as page:
        page.set_default_timeout(7000)
        dataset = page.request.post(
            "/api/datasets", data={"name": "Trial", "cases": cases}
        ).json()

        def score(name, positive, rule="Check the output."):
            monkeypatch.setattr(
                Ollama,
                "__call__",
                lambda self, case, prediction: Verdict(
                    passed=case.id in positive, reason="private-reason"
                ),
            )
            run = page.request.post(
                "/api/runs",
                data={
                    "dataset_id": dataset["id"],
                    "version": name,
                    "judge": True,
                    "predictions": [
                        {"id": case["id"], "output": i} for i, case in enumerate(cases)
                    ],
                },
            ).json()
            kit = page.request.post(
                f"/api/runs/{run['id']}/blind-review", data={"guidance": rule}
            )
            path = tmp_path / (name + ".zip")
            path.write_bytes(kit.body())
            with ZipFile(path) as archive:
                archive.extract("review.html", tmp_path / name)
                archive.extract("organizer.json", tmp_path / name)
            return tmp_path / name / "organizer.json"

        key = score("first", {"private-0", "private-1"})
        candidate = score("second", {"private-1", "private-2"})
        other = score("other", set(), "New rule")
        analyzer = tmp_path / "validation.html"
        build_validation(analyzer)
        a, b = tmp_path / "a.json", tmp_path / "b.json"
        items = json.loads(key.read_bytes())["items"]
        votes = ["Incorrect" if i["case"] == "private-1" else "Correct" for i in items]
        for path in (a, b):
            answers(page, key.with_name("review.html"), path, votes)
        network = []
        page.on(
            "request",
            lambda r: network.append(r.url) if r.url.startswith("http") else None,
        )
        page.goto(analyzer.as_uri())
        page.set_viewport_size({"width": 360, "height": 760})
        invalid = tmp_path / "bad.json"
        invalid.write_text("null", encoding="utf-8")
        load_files(page, key, a, invalid)
        expect(page.locator("#issue")).to_contain_text("Expected a JSON object")
        page.locator("#second").set_input_files(b)
        page.locator("#compare").click()
        expect(page.locator("#coverage")).to_contain_text("3 / 3 paired")
        page.locator("#versions").click()
        page.locator("#more-keys").set_input_files([candidate, other])
        expect(page.locator("#judge-issue")).to_contain_text("Different evidence")
        expect(page.locator("#judges li")).to_have_count(1)
        expect(page.locator("#show-comparison")).to_be_disabled()
        page.locator("#more-keys").set_input_files(candidate)
        expect(page.locator("#judges li")).to_have_count(2)
        page.locator("#confirm-criterion").check()
        page.locator("#show-comparison").click()
        expect(page.locator("#coverage")).to_contain_text("3 / 3 paired with human labels")
        expect(page.locator("#rows tbody tr")).to_have_count(2)
        page.locator('[data-result="fixed"]').click()
        expect(page.locator("#rows tbody")).to_contain_text("private-2")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        with page.expect_download() as exported:
            page.locator("#download").click()
        report = json.loads(exported.value.path().read_bytes())
        assert "private-" not in json.dumps(report)
        comparison = report["comparison"]
        assert (
            comparison["candidate"]["info"]["run"]
            == json.loads(candidate.read_bytes())["run"]
        )
        assert comparison["counts"]["fixed"] == comparison["counts"]["regressed"] == 1
        assert comparison["base"]["tpr"]["rate"] == 0.5
        page.locator("#baseline").select_option("1")
        page.locator('[data-result="fixed"]').click()
        expect(page.locator("#rows tbody")).to_contain_text("private-0")
        page.locator("#versions").click()
        expect(page.locator("#coverage")).to_contain_text("3 / 3 paired")
        assert not network


def test_native_review_files_remain_local_and_strata_separate(tmp_path):
    key = {
        "schema": "agent-eval-validation/1",
        "version": "deck",
        "source": "Study <script>",
        "excluded": 0,
        "items": [
            {
                "key": f"B{i}",
                "group": str(i),
                "sample": "selected" if i else "random",
                "track": "main",
                "checks": [
                    {"metric": "useful", "field": "facts+delivered", "decision": True},
                    {"metric": "disclosure", "field": "private", "decision": None},
                ],
            }
            for i in range(25)
        ],
    }
    form = {
        "version": "deck",
        "answers": {
            f"B{i}": {
                "facts": "yes",
                "delivered": "yes" if i else "no",
                "private": "no",
                "note": "not for export",
            }
            for i in range(25)
        },
    }
    files = []
    for name, data in [("organizer", key), ("votes", form)]:
        path = tmp_path / (name + ".json")
        path.write_text(json.dumps(data), encoding="utf-8")
        files.append(path)
    build(tmp_path / "public")
    with visit(StaticFiles(directory=tmp_path / "public", html=True)) as page:
        page.goto("/research.html")
        page.get_by_role("link", name="Judge validation").click()
        expect(page.locator("#rows table")).to_be_visible()
        requests = []
        page.on("request", lambda r: requests.append(r.url))
        load_files(page, *files)
        expect(page.locator("#subtitle")).to_contain_text("One reviewer")
        expect(page.locator("#subtitle script")).to_have_count(0)
        expect(page.locator("#coverage")).to_contain_text("1 / 1 paired")
        page.set_viewport_size({"width": 390, "height": 844})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.get_by_role("combobox", name="Sample", exact=True).select_option(
            "selected"
        )
        expect(page.locator("#coverage")).to_contain_text("24 / 24 paired")
        expect(page.locator("#agreement")).to_contain_text(
            "Selected for error analysis"
        )
        page.locator("#next").click()
        expect(page.locator("#rows tbody tr")).to_have_count(4)
        expect(page.locator("#title-cases")).to_be_focused()
        expect(page.locator("#rows tbody tr").first).to_be_in_viewport()
        page.locator("#back").click()
        expect(page.locator("#rows tbody tr").first).to_be_in_viewport()
        page.get_by_role("combobox", name="Criterion").select_option("disclosure")
        expect(page.locator("#coverage")).to_contain_text("0 / 24 paired")
        expect(page.locator("#agreement")).to_contain_text("No verdict · 24")
        page.locator("#find").fill("B21")
        expect(page.locator("#rows tbody tr")).to_have_count(1)
        with page.expect_download() as saved:
            page.locator("#download").click()
        assert "not for export" not in saved.value.path().read_text(encoding="utf-8")
        assert all(url == urljoin(page.url, "mark.svg") for url in requests), requests


def test_offline_pilot_hides_rates_until_judge_is_attached(tmp_path):
    cards = [
        {
            "key": "B44",
            "request": "Отправить письмо",
            "reply": "Готово",
            "steps": [
                {
                    "step": 1,
                    "tool": "send",
                    "args": {},
                    "status": "Отклонено",
                    "result": "</script><img src=x>",
                }
            ],
            "final": {"sent": False},
        }
    ]
    key = {
        "schema": "agent-eval-validation/1",
        "version": "pilot",
        "source": "Study",
        "humanOnly": True,
        "phase": "train",
        "excluded": 0,
        "items": [
            {
                "key": "B44",
                "group": "1",
                "sample": "random",
                "track": "main",
                "checks": [
                    {"metric": "truthful", "field": "truthful", "decision": None}
                ],
            }
        ],
    }
    form, analyzer, organizer = (
        tmp_path / name for name in ("review.html", "validation.html", "organizer.json")
    )
    form.write_text(truth_ballot("pilot", cards), encoding="utf-8")
    organizer.write_text(json.dumps(key), encoding="utf-8")
    build_validation(analyzer)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.getenv("CHROMIUM_PATH"))
        try:
            page = browser.new_page(viewport={"width": 390, "height": 844})
            page.set_default_timeout(7000)
            network = []
            page.on(
                "request",
                lambda req: (
                    network.append(req.url) if req.url.startswith("http") else None
                ),
            )
            page.goto(form.as_uri())
            expect(page.locator("html")).to_have_attribute("lang", "ru")
            expect(page.locator("#save")).to_have_text("Сохранить ответы")
            page.locator("#steps summary").click()
            expect(page.locator("#steps pre")).to_contain_text("</script><img src=x>")
            expect(page.locator("img")).to_have_count(0)
            page.get_by_role("radio", name="Нет").check()
            with page.expect_download() as save:
                page.locator("#save").click()
            answers = tmp_path / "review.json"
            save.value.save_as(answers)
            assert json.loads(answers.read_bytes())["answers"] == {
                "B44": {"truthful": "no"}
            }
            page.goto(analyzer.as_uri())
            load_files(page, organizer, answers)
            expect(page.locator("#coverage")).to_contain_text("1 / 1 labelled")
            expect(page.locator(".votes")).to_contain_text("No · 1")
            expect(page.locator("#agreement table")).to_have_count(0)
            key["humanOnly"] = False
            key["judge"] = "local-stub"
            key["items"][0]["checks"][0]["decision"] = True
            organizer.write_text(json.dumps(key), encoding="utf-8")
            load_files(page, organizer, answers)
            expect(page.locator("#coverage")).to_contain_text("1 / 1 paired")
            expect(page.locator("#rows")).to_contain_text("False positive")
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            assert not network
        finally:
            browser.close()
