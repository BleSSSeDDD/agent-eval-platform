from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from agent_eval import review
from agent_eval.api import app
from agent_eval.store import Store


@pytest.fixture
def api():
    with TestClient(app, base_url="http://localhost") as client:
        yield client


def _run(api, count=6):
    cases = [
        {"id": f"case_{n}", "input": n, "expected": 9007199254740993}
        for n in range(count)
    ] + [{"id": "runtime", "input": "broken", "expected": 0}]
    dataset = api.post("/api/datasets", json={"name": "sample", "cases": cases}).json()
    predictions = [{"id": c["id"], "output": c["expected"]} for c in cases[:-1]] + [
        {"id": "runtime", "error": "timeout"}
    ]
    run = api.post(
        "/api/runs",
        json={"dataset_id": dataset["id"], "predictions": predictions, "version": "v"},
    ).json()
    return "/api/review/" + run["id"]


def _vote(api, path, who, vote, revision=0, comment=""):
    response = api.put(
        path,
        json={
            "reviewer": who,
            "human_ok": vote,
            "revision": revision,
            "comment": comment,
        },
    )
    response.raise_for_status()
    assert response.json()["revision"] == revision + 1


def test_blind_queue_omits_shared_labels_comments_and_vote_counts(api):
    root = _run(api, 4)
    path = root + "/case_0"
    initial = api.get(root + "?reviewer=Lin&blind=true").json()
    _vote(api, path, "Ann", True, comment="Do not reveal")
    _vote(api, path, "Bob", True)
    api.post(
        path + "/publish", json={"correct": 2, "incorrect": 0, "previous": None}
    ).raise_for_status()
    assert api.get(root + "?reviewer=Lin&blind=true").json() == initial
    assert "human_ok" not in initial["selected"]
    _vote(api, path, "Lin", False, comment="my own note")
    page = api.get(root + "?reviewer=Lin&blind=true").json()
    assert page["counts"] == {"eligible": 4, "excluded": 1, "mine": 1}
    assert page["items"][0] == {"id": "case_0", "mine": True}
    assert [r["comment"] for r in page["selected"]["reviews"]] == ["my own note"]
    assert (
        api.get(root + "?reviewer=Lin&blind=true&filter=pending").json()["matched"] == 3
    )
    assert api.get(root + "?blind=true&filter=disagreements").status_code == 422
    assert api.get(root + "?blind=true").json()["selected"]["reviews"] == []
    assert api.get(root).json()["selected"]["human_ok"] is True


def test_windowed_queue_and_personal_progress(api, monkeypatch):
    root = _run(api, 121)
    other = _run(api, 2)
    monkeypatch.setattr(Store, "report", lambda *args: pytest.fail("unbounded read"))
    _vote(api, root + "/case_0", " Ann ", True)
    _vote(api, root + "/case_1", "Bob", False)
    _vote(api, root + "/case_2", "Ann", None, comment=" investigate ")
    page = api.get(root + "?reviewer=Ann&focus=case_106&limit=10").json()
    assert page["offset"] == 100 and page["matched"] == 121
    assert len(page["items"]) == 10 and "output" not in page["items"][0]
    assert page["selected"]["id"] == "case_106"
    assert (
        page["selected"]["output"] == page["selected"]["expected"] == "9007199254740993"
    )
    assert page["counts"] == {
        "eligible": 121,
        "excluded": 1,
        "reviewed": 2,
        "mine": 1,
        "overlap": 0,
        "unanimous": 0,
        "disagreements": 0,
    }
    assert not page["pairs"]
    assert api.get(root + "?reviewer=Ann&filter=pending").json()["matched"] == 120
    assert api.get(root + "?filter=pending").status_code == 422
    assert api.get(root + "?filter=disagreements").json()["selected"] is None
    unreviewed = api.get(root + "?filter=unreviewed").json()
    assert unreviewed["matched"] == 119
    assert unreviewed["selected"]["reviews"][0]["comment"] == "investigate"
    assert api.get(root + "?q=%25").json()["matched"] == 0
    assert api.get(root + "?q=CASE_106").json()["matched"] == 1
    assert api.get(root + "?limit=10&offset=121").json()["offset"] == 120
    assert api.get(other).json()["counts"]["reviewed"] == 0


def test_agreement_uses_only_shared_votes_across_pages(api):
    root = _run(api)
    for who, decisions in [
        ("A", [True, True, False, False, True]),
        ("B", [True, False, False, False]),
        ("C", [True, True]),
    ]:
        for i, decision in enumerate(decisions):
            _vote(api, root + f"/case_{i}", who, decision)
    page = api.get(root + "?limit=1&filter=disagreements").json()
    assert page["matched"] == 1
    assert page["items"] == [
        {"id": "case_1", "correct": 2, "incorrect": 1, "mine": False}
    ]
    counts = page["counts"]
    assert (counts["overlap"], counts["unanimous"], counts["reviewed"]) == (4, 3, 5)
    ab, ac, bc = page["pairs"]
    assert (ab["agreed"], ab["shared"], ab["agreement"], ab["kappa"]) == (
        3,
        4,
        0.75,
        0.5,
    )
    assert ac["shared"] == 2 and ac["agreement"] == 1 and ac["kappa"] is None
    assert bc["shared"] == 2 and bc["agreement"] == 0.5 and bc["kappa"] == 0
    _vote(api, root + "/case_1", "B", True, 1, "updated")
    assert api.get(root + "?filter=disagreements").json()["matched"] == 0
    _vote(api, root + "/case_1", "B", None, 2)
    fresh = api.get(root + "?reviewer=B&focus=case_1").json()
    assert fresh["pairs"][0]["shared"] == 3
    assert next(r for r in fresh["selected"]["reviews"] if r["mine"])["revision"] == 3
    assert len(api.get(root + "?focus=case_1").json()["selected"]["reviews"]) == 2


def test_shared_label_requires_explicit_majority_and_current_snapshot(api, monkeypatch):
    from agent_eval.integrations import Ollama, Verdict

    monkeypatch.setenv("OLLAMA_MODEL", "fake")
    monkeypatch.setattr(
        Ollama, "__call__", lambda *args: Verdict(passed=True, reason="test")
    )
    run = api.post(
        "/api/runs", json={"dataset_id": "demo", "version": "v2", "judge": True}
    ).json()
    report = "/api/runs/" + run["id"]
    case = run["results"][0]["case"]["id"]
    shared = report + "/labels/" + case
    root = "/api/review/" + run["id"]
    path = root + "/" + case
    api.patch(shared, json={"human_ok": False}).raise_for_status()
    assert api.get(root).json()["counts"]["reviewed"] == 0
    _vote(api, path, "A", True)

    def publish(yes, no, previous):
        return api.post(
            path + "/publish",
            json={"correct": yes, "incorrect": no, "previous": previous},
        )

    assert publish(1, 0, False).status_code == 409
    _vote(api, path, "B", False)
    assert publish(1, 1, False).status_code == 409
    _vote(api, path, "C", True)
    assert api.get(report).json()["calibration"]["fp"] == 1
    assert publish(2, 0, False).status_code == 409
    api.patch(shared, json={"human_ok": None}).raise_for_status()
    assert publish(2, 1, False).status_code == 409
    assert publish(2, 1, None).json() == {"human_ok": True}
    _vote(api, path, "A", None, 1)
    assert publish(1, 1, True).status_code == 409
    assert api.get(report + "/page").json()["report"]["calibration"]["tp"] == 1
    assert api.get(report + "/export").json()["results"][0]["human_ok"] is True
    assert api.get(root).json()["selected"]["human_ok"] is True


def test_signed_in_identity_cannot_edit_other_reviewers(api):
    root = _run(api)
    path = root + "/case_0"
    _vote(api, path, "Alex", False)
    signed = FastAPI()
    signed.state.store = app.state.store

    @signed.middleware("http")
    async def identify(request: Request, call_next):
        request.state.user = "Alex"
        return await call_next(request)

    signed.include_router(review.router)
    with TestClient(signed) as account:
        _vote(account, path, None, True, comment="ok")
        forged = {"reviewer": "Bob", "human_ok": False, "revision": 0}
        assert account.put(path, json=forged).status_code == 403
        assert account.get(root + "?reviewer=Bob").status_code == 403
        own = account.get(root).json()["selected"]["reviews"]
        assert len(own) == 2
        assert all(r["mine"] == r["human_ok"] == (not r["local"]) for r in own)
    _vote(api, path, "Alex", False, 1, "local")
    assert (
        next(r for r in api.get(root).json()["selected"]["reviews"] if not r["local"])[
            "comment"
        ]
        == "ok"
    )


def test_concurrent_edits_conflict_and_reviews_survive_restart():
    with TestClient(app, base_url="http://localhost") as api:
        path = _run(api)
        body = {"reviewer": "A", "revision": 0, "human_ok": True}
        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = pool.map(
                lambda v: api.put(path + "/case_0", json={**body, "human_ok": v}),
                [True, False],
            )
            assert sorted(r.status_code for r in responses) == [200, 409]
    with TestClient(app, base_url="http://localhost") as reopened:
        assert reopened.get(path).json()["selected"]["reviews"][0]["revision"] == 1


def test_validation_and_skipped_cases(api):
    root = _run(api)
    body = {"reviewer": "A", "revision": 0, "human_ok": True}
    for changes in [
        {"human_ok": 1},
        {"human_ok": None},
        {"reviewer": " "},
        {"reviewer": None},
        {"reviewer": "x\x00y"},
        {"comment": "x" * 4001},
        {"revision": -1},
        {"author": "B"},
    ]:
        assert api.put(root + "/case_1", json={**body, **changes}).status_code == 422
    assert api.put(root + "/runtime", json=body).status_code == 422
    assert api.put(root + "/unknown", json=body).status_code == 404
    assert api.get("/api/review/missing").status_code == 404
    for params in ["limit=0", "limit=101", "offset=-1", "filter=none", "q=%00"]:
        assert api.get(root + "?" + params).status_code == 422
