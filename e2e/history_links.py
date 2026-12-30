"""A saved summary must remain independent of the comparison in the current tab."""

import json
from urllib.parse import urljoin

from fastapi.staticfiles import StaticFiles
from playwright.sync_api import expect

from agent_eval.api import app
from e2e.browser import visit
from e2e.validation import load_files
from scripts.build_validation import build


def pilot(page):
    def file(data):
        return {
            "name": "example.json",
            "mimeType": "application/json",
            "buffer": json.dumps(data).encode(),
        }

    def organizer(run, decision):
        return file(
            {
                "schema": "agent-eval-validation/1",
                "version": "blind",
                "source": "Trial",
                "phase": "train",
                "assignment": "frozen",
                "judgeInfo": {"run": run, "model": run},
                "excluded": 0,
                "items": [
                    {
                        "key": "B001",
                        "case": "secret",
                        "group": "g1",
                        "track": "answers",
                        "sample": "run",
                        "checks": [
                            {
                                "metric": "answer",
                                "field": "answer",
                                "decision": decision,
                            }
                        ],
                    }
                ],
            }
        )

    ballot = file({"version": "blind", "answers": {"B001": {"answer": "yes"}}})
    load_files(page, organizer("baseline", False), ballot)
    page.locator("#versions").click()
    page.locator("#more-keys").set_input_files(organizer("candidate", True))
    page.locator("#confirm-criterion").check()
    page.locator("#show-comparison").click()
    expect(page.locator("#coverage")).to_contain_text("1 / 1 paired")


def test_project_history_link_beyond_first_page(tmp_path, monkeypatch):
    monkeypatch.setenv("EVAL_SQLITE", str(tmp_path / "pilot.db"))
    with visit(app) as page:
        page.set_default_timeout(6000)
        page.set_viewport_size({"width": 320, "height": 780})
        page.add_init_script(
            "navigator.clipboard.writeText = async url => { window.copied = url; };"
        )
        page.goto("/validation.html")
        pilot(page)
        history = page.locator('[data-view="history"]')
        history.click()
        page.locator("#save-name").fill("First pilot")
        with page.expect_response(
            lambda r: (
                r.url.endswith("/api/judge-history") and r.request.method == "POST"
            )
        ) as stored:
            page.locator("#store").click()
        assert stored.value.status == 201, stored.value.text()
        item = stored.value.json()
        link = page.get_by_role("link", name="First pilot")
        target = "./validation.html?project=default#history=" + item["id"]
        expect(link).to_have_attribute("href", target)
        page.locator("#save-name").fill("Unsaved name")
        with page.context.expect_page(timeout=8000) as popup:
            link.click(modifiers=["ControlOrMeta"])
        expect(popup.value.locator("#past h2")).to_have_text("First pilot")
        expect(popup.value.locator("#versions")).to_be_hidden()
        popup.value.close()
        expect(page.locator("#save-name")).to_have_value("Unsaved name")
        link.click()
        expect(page.locator("#store")).to_be_hidden()
        expect(page.locator("#past")).to_contain_text("Draft")
        page.locator('[data-history="link"]').click()
        expect(page.locator("#history-message")).to_contain_text("Link copied")
        assert page.evaluate("window.copied") == urljoin(page.url, target)
        page.evaluate(
            "() => { navigator.clipboard.writeText = async () => { throw Error(); }; }"
        )
        page.locator('[data-history="link"]').click()
        expect(page.get_by_label("Comparison link")).to_have_value(
            urljoin(page.url, target)
        )
        page.locator('[data-history="back"]').click()
        expect(link).to_be_focused()
        expect(page.locator("#save-name")).to_have_value("Unsaved name")
        page.locator('[data-view="scores"]').click()
        expect(page.locator("#agreement")).to_contain_text("Fixed · 1")

        page.locator("#sample").click()
        page.locator("#versions").click()
        history.click()
        expect(page.locator("#store")).to_be_hidden()
        link.click()
        expect(page.locator("#subtitle")).to_be_hidden()
        expect(page.locator("#past")).to_contain_text("One reviewer · Pilot")
        expect(page.locator("#past")).to_contain_text("All answers")
        expect(page.locator("#past")).to_contain_text("Correct answer")
        expect(page.locator("#past")).to_contain_text("train")
        expect(page.locator("#store")).to_be_hidden()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")

        summary = stored.value.request.post_data_json
        for i in range(50):
            summary["title"] = summary["candidate"]["info"]["run"] = f"Later {i}"
            assert page.request.post("/api/judge-history", data=summary).ok
        first = page.request.get("/api/judge-history").json()
        assert first["more"] and item["id"] not in [r["id"] for r in first["items"]]
        page.goto(target)
        expect(page.locator("#past h2")).to_have_text("First pilot")
        expect(page.locator("#past")).not_to_contain_text("Two reviewers")
        page.locator('[data-history="back"]').click()
        expect(page.locator("#older")).to_be_visible()
        assert "#history=" not in page.url
        page.locator("#older").click()
        link.click()
        page.once("dialog", lambda dialog: dialog.accept())
        page.locator('[data-history="delete"]').click()
        expect(page.locator("#history-message")).to_have_text("Comparison deleted.")
        page.goto(target)
        expect(page.locator("#history-message")).to_contain_text("no longer available")
        expect(page.locator("#store")).to_be_hidden()
        page.locator('[data-history="back"]').click()
        expect(page.locator("#saved tbody tr")).to_have_count(50)
        expect(page.locator("#older")).to_be_hidden()


def test_offline_history_has_no_server_links_and_separates_old_series(tmp_path):
    path = tmp_path / "validation.html"
    build(path)
    with visit(StaticFiles(directory=tmp_path)) as page:
        page.set_default_timeout(6000)
        requests = []
        page.on(
            "request", lambda r: requests.append(r.url) if "/api/" in r.url else None
        )
        page.goto(path.as_uri())
        page.locator("#versions").click()
        page.locator('[data-view="history"]').click()
        page.locator("#store").click()
        page.locator('[data-history="view"]').click()
        expect(page.locator('[data-history="link"]')).to_have_count(0)
        expect(page.locator("#past a")).to_have_count(0)
        expect(page.locator("#store")).to_be_hidden()
        page.evaluate(
            """() => new Promise((resolve, reject) => {
              const db = indexedDB.open('agent-eval-judge-history');
              db.onsuccess = () => {
                const tx = db.result.transaction('comparisons', 'readwrite');
                const table = tx.objectStore('comparisons');
                const all = table.getAll();
                all.onsuccess = () => {
                  const [item] = all.result;
                  delete item.status;
                  table.add({...item,id:'a'.repeat(64),title:'Legacy pilot',reviewers:1});
                  table.add({...item,id:'b'.repeat(64),title:'Training',phase:'train'});
                };
                tx.oncomplete = () => { db.result.close(); resolve(); };
                tx.onabort = () => reject(tx.error);
              };
            })"""
        )
        page.reload()
        page.locator('[data-view="history"]').click()
        expect(page.locator("#saved table")).to_have_count(3)
        page.get_by_role("button", name="Legacy pilot").click()
        expect(page.locator("#past")).to_contain_text("One reviewer · Pilot")
        expect(page.locator("#past strong").first).to_have_text("Legacy")
        assert not requests
