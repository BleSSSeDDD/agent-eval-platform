from fastapi.staticfiles import StaticFiles
from playwright.sync_api import expect

from e2e.browser import visit
from scripts.build_demo import build


def test_studio_demo_uses_only_bundled_reports(tmp_path, monkeypatch):
    database = tmp_path / "private.sqlite3"
    monkeypatch.setenv("EVAL_SQLITE", str(database))
    monkeypatch.setenv("DATABASE_URL", "invalid://must-not-connect")
    site = tmp_path / "site"
    build(site / "demo")
    assert not database.exists()
    with visit(StaticFiles(directory=site, html=True)) as page:
        page.set_viewport_size({"width": 390, "height": 844})
        requests = []
        page.on("request", lambda r: requests.append(r.url))
        page.goto("/demo/#runs/search-v1?case=by-city")
        page.get_by_role("link", name="Trace ↗").click()
        expect(page.locator("select[name=case]")).to_have_value("by-city")
        expect(page.locator(".trace-tree")).to_be_visible()
        page.locator("select[name=filter]").select_option("errors")
        expect(page.get_by_text("No matching cases")).to_be_visible()
        page.get_by_role("link", name="Analytics", exact=True).click()
        expect(page.locator("select[name=baseline_id]")).to_have_value("search-v1")
        page.locator("select[name=baseline_id]").select_option("search-v2")
        expect(page.locator("select[name=baseline_id]")).to_have_value("search-v2")
        page.locator("select[name=dataset_id]").select_option("internhub")
        expect(page.locator("select[name=baseline_id]")).to_have_value(
            "internhub-current"
        )
        expect(page.get_by_role("link", name="Experiments")).to_have_count(0)
        page.goto("/demo/#runs/internhub-concise?case=no-salary")
        table = page.get_by_role("table", name="Vacancy differences")
        expect(table).to_contain_text("Minimum salary")
        expect(table.locator("tbody td").last).to_have_text("5000")
        page.get_by_text("Full JSON", exact=False).click()
        expect(page.locator("#details details .split")).to_be_visible()
        assert page.evaluate("document.body.scrollWidth <= innerWidth")
        assert not any("/api/" in url for url in requests)
