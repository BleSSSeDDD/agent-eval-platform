"""Verify the assignment, comparison, drill-down and persistence boundaries."""

import json

from fastapi.staticfiles import StaticFiles
from playwright.sync_api import expect

from agent_eval.api import app
from e2e.browser import visit
from scripts.build_demo import build


def test_example_dispute_and_saved_comparison(tmp_path):
    site = tmp_path / "demo"
    build(site)
    with visit(StaticFiles(directory=site, html=True)) as page:
        page.set_default_timeout(6000)
        requests = []
        page.on(
            "request", lambda r: requests.append(r.url) if "/api/" in r.url else None
        )
        page.set_viewport_size({"width": 320, "height": 760})
        page.goto("/studio.html#assignments")
        page.get_by_role("link", name="Open disputes for Lee").click()
        page.get_by_role("radio", name="Incorrect", exact=True).check()
        page.get_by_role("button", name="Save vote").click()
        page.get_by_role("link", name="Back to assignments").click()
        expect(page.locator("body")).to_contain_text("1 of 1 disputes resolved")
        page.get_by_role("link", name="Compare with judge").click()
        expect(page.locator("#agreement")).to_contain_text(
            "Resolved by a third reviewer · 1"
        )
        page.locator("#versions").click()
        expect(page.locator("#coverage")).to_contain_text("2 / 3 paired")
        expect(page.locator("#agreement")).to_contain_text("Fixed · 1")
        page.locator('[data-view="errors"]').click()
        expect(page.locator("#breakdown")).to_contain_text("Lookup")
        assert page.locator("#breakdown .scroll").evaluate(
            "el => el.scrollWidth <= el.clientWidth"
        )
        page.locator('#breakdown [data-type="fp"]').click()
        expect(page.locator("#rows tbody tr")).to_have_count(1)
        expect(page.locator("#rows tbody")).to_contain_text("B002")
        page.locator("#clear-group").click()
        expect(page.locator("#filter")).to_be_focused()
        expect(page.locator("#rows tbody tr")).to_have_count(3)

        page.locator('[data-view="history"]').click()
        page.locator("#save-name").fill("Exercise <img src=x>")
        page.locator("#store").click()
        expect(page.locator("#saved table")).to_have_count(1)
        page.locator("#store").click()
        expect(page.locator("#history-message")).to_contain_text("already saved")
        page.reload()
        page.locator('[data-view="history"]').click()
        expect(page.locator("#saved tbody")).to_contain_text("Exercise <img src=x>")
        expect(page.locator("#saved img")).to_have_count(0)
        assert page.locator("#saved .scroll").evaluate(
            "el => el.scrollWidth <= el.clientWidth"
        )
        page.locator('[data-history="view"]').click()
        expect(page.locator("#past")).to_contain_text("Fixed · 1")
        expect(page.locator("#past")).to_contain_text("demo-2")
        page.once("dialog", lambda d: d.accept())
        page.locator('[data-history="delete"]').click()
        expect(page.locator("#saved")).to_contain_text("No comparisons saved")
        page.locator(".setup summary").click()
        page.locator(".setup a").click()
        expect(page.get_by_role("heading", name="Review assignments")).to_be_visible()
        assert not requests


def assignment(request):
    cases = [
        {"id": "secret-1", "input": "A", "expected": "12", "category": "Totals"},
        {"id": "secret-2", "input": "B", "expected": "34", "category": "Lookup"},
    ]
    dataset = request.post(
        "/api/datasets", data={"name": "Trial", "cases": cases}
    ).json()

    def run(rule):
        evaluator = request.post(
            "/api/evaluators",
            data={"name": rule, "config": {"kind": "offline", "rule": rule}},
        ).json()
        response = request.post(
            "/api/runs",
            data={
                "version": rule,
                "dataset_id": dataset["id"],
                "evaluator_id": evaluator["id"],
                "predictions": [
                    {"id": c["id"], "output": c["expected"] + " items"} for c in cases
                ],
            },
        )
        assert response.ok
        return response.json()["id"]

    first, second = run("exact"), run("contains")
    key = request.post(
        "/api/assignments",
        data={"run_id": first, "reviewers": ["A", "B"], "arbiter": "C"},
    ).json()["id"]
    return key, second


def compare(page, second):
    page.locator("#versions").click()
    page.locator("#project-run").select_option(second)
    page.locator("#link-run").click()
    expect(page.locator("#judges li")).to_have_count(2)
    expect(page.locator("#link-run")).to_be_disabled()
    page.locator("#confirm-criterion").check()
    page.locator("#show-comparison").click()


def test_link_another_project_run_with_no_file_upload(tmp_path, monkeypatch):
    monkeypatch.setenv("EVAL_SQLITE", str(tmp_path / "votes.db"))
    with visit(app) as page:
        page.set_default_timeout(6000)
        request = page.request
        key, second = assignment(request)
        path = "/api/assignments/" + key
        for person in "AB":
            queue = request.get(path + "/queue?reviewer=" + person).json()
            for card in queue["cards"]:
                vote = "yes" if json.loads(card["input"]) == "A" else "no"
                assert request.put(
                    path + "/votes/" + card["key"],
                    data={"reviewer": person, "vote": vote},
                ).ok
        page.goto("/validation.html#assignment=" + key)
        expect(page.locator("#coverage")).to_contain_text("2 / 2 paired")
        compare(page, second)
        expect(page.locator("#agreement")).to_contain_text("Regressed · 1")
        expect(page.locator("#agreement")).to_contain_text("Fixed · 1")
        page.locator('[data-view="errors"]').click()
        expect(page.locator("#breakdown tbody tr")).to_have_count(4)
        page.locator('#breakdown [data-type="fp"]').click()
        expect(page.locator("#rows tbody")).to_contain_text("secret-2")
        with page.expect_download() as save:
            page.locator("#download").click()
        saved = save.value.path().read_bytes()
        assert b"secret-" not in saved
        report = json.loads(saved)
        assert report["comparison"]["candidate"]["info"]["run"] == second
        assert report["comparison"]["base"]["coverage"]["rate"] == 1
        assert report["comparison"]["deltas"]["tpr"]["delta"] == 1
        assert len(report["errorAnalysis"]["groups"]) == 4

        page.locator('[data-view="history"]').click()
        page.locator("#save-name").fill("Version check")
        with page.expect_response(
            lambda r: (
                r.url.endswith("/api/judge-history") and r.request.method == "POST"
            )
        ) as stored:
            page.locator("#store").click()
        assert stored.value.status == 201, stored.value.text()
        receipt = stored.value.json()
        body = stored.value.request.post_data_json
        assert not {"rows", "author", "id", "saved", "scope"}.intersection(body)
        assert all(
            word not in json.dumps(body) for word in ("secret-", "12 items", "B001")
        )
        expect(page.locator("#saved table")).to_have_count(1)
        page.locator("#store").click()
        expect(page.locator("#history-message")).to_contain_text("already saved")
        other = page.context.browser.new_page()
        try:
            other.goto(page.url.split("#")[0])
            other.locator('[data-view="history"]').click()
            expect(other.locator("#saved")).to_contain_text("Version check")
            other.locator('[data-history="view"]').click()
            expect(other.locator("#past")).to_contain_text(second)
            other.once("dialog", lambda d: d.accept())
            other.locator('[data-history="delete"]').click()
            expect(other.locator("#saved")).to_contain_text("No comparisons saved")
        finally:
            other.close()
        assert request.get("/api/judge-history").json()["items"] == []

        # An upgrade must not publish the organizer's private browser history.
        page.locator("#legacy-history").click()
        expect(page.locator("#saved")).to_contain_text("No earlier comparisons")
        page.evaluate(
            """entry => new Promise((resolve, reject) => {
              const db = indexedDB.open('agent-eval-judge-history');
              db.onsuccess = () => {
                const tx = db.result.transaction('comparisons', 'readwrite');
                tx.objectStore('comparisons').add(entry);
                tx.oncomplete = () => { db.result.close(); resolve(); };
                tx.onabort = () => reject(tx.error);
              };
            })""",
            {**body, **receipt, "scope": "browser"},
        )
        page.reload()
        page.locator('[data-view="history"]').click()
        expect(page.locator("#saved")).to_contain_text("No comparisons saved")
        page.locator("#legacy-history").click()
        page.locator('[data-history="view"]').click()
        page.once("dialog", lambda d: d.dismiss())
        page.locator('[data-history="copy"]').click()
        assert request.get("/api/judge-history").json()["items"] == []
        page.once("dialog", lambda d: d.accept())
        page.locator('[data-history="copy"]').click()
        expect(page.locator("#history-message")).to_contain_text("Copied to Default")
        expect(page.locator("#saved")).to_contain_text("Version check")
        restored = request.get("/api/judge-history").json()["items"][0]
        assert restored["id"] != receipt["id"] and restored["title"] == body["title"]
        assert request.get("/api/judge-history/" + receipt["id"]).status == 404


def test_refresh_votes_draft_and_final_permalinks(tmp_path, monkeypatch):
    monkeypatch.setenv("EVAL_SQLITE", str(tmp_path / "revisions.db"))
    with visit(app) as page:
        page.set_default_timeout(8000)
        api = page.request
        key, other = assignment(api)
        path = "/api/assignments/" + key
        cards = api.get(path + "/queue?reviewer=A").json()["cards"]

        def vote(person, index, value):
            assert api.put(
                path + "/votes/" + cards[index]["key"],
                data={"reviewer": person, "vote": value},
            ).ok

        vote("A", 0, "yes")
        vote("B", 0, "yes")
        page.goto("/validation.html#assignment=" + key)
        expect(page.locator("#revision-state")).to_contain_text("Draft")
        draft = page.locator("#revision").input_value()
        compare(page, other)
        history = page.locator('[data-view="history"]')
        results = page.locator('[data-view="scores"]')
        history.click()
        page.locator("#save-name").fill("First pair")
        page.locator("#store").click()
        expect(page.locator("#saved table")).to_have_count(1)
        saved = api.get("/api/judge-history").json()["items"][0]
        assert saved["annotation"]["revision"] == int(draft)
        assert saved["status"] == "draft"

        vote("A", 1, "yes")
        vote("B", 1, "no")
        vote("C", 1, "no")
        page.locator("#save-name").fill("Full review")
        with page.expect_response(
            lambda r: (
                r.request.method == "POST" and r.url.endswith("/api/judge-history")
            )
        ) as stale:
            page.locator("#store").click()
        assert stale.value.status == 412
        expect(page.locator("#history-message")).to_contain_text("changed")
        results.click()
        page.locator("#download").click()
        expect(page.locator("#revision-issue")).to_contain_text("Refresh")
        page.locator("#latest").click()
        expect(page.locator("#revision-state")).to_contain_text("Final")
        expect(page.locator("#coverage")).to_contain_text("2 / 2 paired")
        expect(page.locator("#candidate")).to_have_value("1")
        waiting = []
        page.route("**/validation", waiting.append, times=1)
        with page.expect_download() as save:
            with page.expect_request("**/validation"):
                page.locator("#download").click()
            page.locator("#baseline").select_option("1")
            page.locator("#versions").click()
            waiting.pop().continue_()
        assert save.value.suggested_filename == "judge-comparison.json"
        report = json.loads(save.value.path().read_bytes())
        assert report["annotation"]["status"] == "final"
        assert report["comparison"]["candidate"]["info"]["run"] == other
        assert report["reports"][0]["rows"][1]["third"] == "no"

        page.locator("#versions").click()
        page.locator("#baseline").select_option("0")
        history.click()
        expect(page.locator("#save-name")).to_have_value("Full review")
        page.locator("#store").click()
        expect(page.locator("#saved tbody tr")).to_have_count(2)
        final, original = api.get("/api/judge-history").json()["items"]
        assert final["status"] == "final" and final["paired"] == 2
        assert final["annotation"]["revision"] > int(draft)
        assert original == saved
        page.goto("/validation.html?project=default#history=" + saved["id"])
        expect(page.locator("#past")).to_contain_text("First pair")
        page.reload()
        expect(page.locator("#past")).to_contain_text("1 / 2 paired")
        page.locator('#past a[href*="assignment="]').click()
        expect(page.locator("#coverage")).to_contain_text("1 / 2 paired")
        expect(page.locator("#revision")).to_have_value(draft)
        expect(page.locator("#revision-state")).to_contain_text("Saved version")
        page.locator("#latest").click()
        expect(page.locator("#coverage")).to_contain_text("2 / 2 paired")
        page.locator("#revision").select_option(draft)
        expect(page.locator("#coverage")).to_contain_text("1 / 2 paired")
        assert "revision=" + draft in page.url
