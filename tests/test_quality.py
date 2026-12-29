import json

import pytest
from fastapi.testclient import TestClient

from agent_eval.api import app
from agent_eval.core import evaluate
from agent_eval.models import Dataset, RunInput
from agent_eval.quality import Limits, Policy, evaluate_gate, main, markdown
from agent_eval.store import ROOT


def report(outputs=(1, 1), **measurements):
    data = Dataset(
        id="set",
        name="Internals",
        cases=[
            {"id": str(i), "input": "private prompt", "expected": 1}
            for i in range(len(outputs))
        ],
    )
    predictions = [
        {
            "id": str(i),
            **({"error": "private failure"} if answer is None else {"output": answer}),
            **{name: values[i] for name, values in measurements.items()},
        }
        for i, answer in enumerate(outputs)
    ]
    return evaluate(
        data, RunInput(dataset_id="set", version="test", predictions=predictions)
    )


def policy(**limits):
    return Policy(name="Test gate", limits=limits)


def indexed(result):
    return {entry["rule"]: entry for entry in result["checks"]}


def test_summary_distinguishes_nearby_rates():
    current = report([1, 1, 0])
    assert evaluate_gate(current, policy(min_pass=2 / 3))["passed"]
    result = evaluate_gate(current, policy(min_pass=0.6666666666666667))
    assert not result["passed"]
    assert "66.66666666666666% | >= 66.66666666666667%" in markdown(result)


def test_absolute_and_relative_boundaries_are_inclusive():
    before = report(
        latency_ms=[5, 2], cost_usd=[0, 0.1], input_tokens=[2, 1], output_tokens=[1, 1]
    )
    now = report(
        [0, 1],
        latency_ms=[5, 7],
        cost_usd=[0.1, 0.2],
        input_tokens=[1, 2],
        output_tokens=[3, 1],
    )
    thresholds = policy(
        min_pass=0.5,
        min_coverage=1,
        max_errors=0,
        max_regressions=1,
        max_p95_ms=7,
        max_cost_usd=0.3,
        max_tokens=7,
        max_pass_drop=0.5,
        max_coverage_drop=0,
        max_error_increase=0,
        max_p95_increase_ms=2,
        max_cost_increase_usd=0.2,
        max_token_increase=2,
    )
    result = evaluate_gate(now, thresholds, before)
    assert result["passed"] and set(indexed(result)) == set(Limits.model_fields)
    assert all(row["value"] == row["limit"] for row in result["checks"])
    assert result["comparison"]["regressions"] == ["0"]
    assert "private" not in markdown(result) and "private" not in json.dumps(result)
    assert "50 pp" in markdown(result)
    strict = policy(
        min_pass=0.6,
        max_regressions=0,
        max_p95_ms=6,
        max_cost_usd=0.29,
        max_tokens=6,
        max_pass_drop=0.49,
        max_p95_increase_ms=1,
        max_cost_increase_usd=0.1,
        max_token_increase=1,
    )
    failed = evaluate_gate(now, strict, before)
    assert not failed["passed"] and not any(row["passed"] for row in failed["checks"])


def test_regressions_use_pairs_even_when_rates_do_not_change():
    before, now = report([1, 0]), report([0, 1])
    assert not now.regressions
    result = evaluate_gate(now, policy(max_regressions=0, max_pass_drop=0), before)
    assert not result["passed"]
    assert result["comparison"] == {"regressions": ["0"], "improvements": ["1"]}
    assert indexed(result)["max_pass_drop"]["passed"]
    assert indexed(result)["max_regressions"]["value"] == 1


def test_exclusions_do_not_turn_into_zero_regressions():
    before, now = report(), report([None, 1])
    result = evaluate_gate(
        now,
        policy(
            max_errors=0,
            min_coverage=1,
            max_error_increase=0,
            max_coverage_drop=0.49,
            max_regressions=1,
        ),
        before,
    )
    assert result["comparison"]["excluded"] == ["0"]
    assert not any(row["passed"] for row in result["checks"])
    assert "unscored" in indexed(result)["max_regressions"]["reason"]
    assert indexed(result)["max_coverage_drop"]["value"] == 0.5
    reverse = evaluate_gate(before, policy(max_regressions=0), now)
    assert not reverse["passed"]


def test_missing_evidence_is_distinct_from_zero():
    missing = report(
        latency_ms=[1, None],
        cost_usd=[None, 0],
        input_tokens=[1, 0],
        output_tokens=[None, 1],
    )
    complete = report(
        latency_ms=[0, 0], cost_usd=[0, 0], input_tokens=[0, 0], output_tokens=[0, 0]
    )
    absolute = policy(max_p95_ms=0, max_cost_usd=0, max_tokens=0)
    changes = policy(
        max_p95_increase_ms=0, max_cost_increase_usd=0, max_token_increase=0
    )
    assert evaluate_gate(complete, absolute)["passed"]
    assert evaluate_gate(missing, policy(min_pass=1))["passed"]
    for now, limits, before, reason in (
        (missing, absolute, None, "candidate"),
        (missing, changes, complete, "candidate"),
        (complete, changes, missing, "baseline"),
        (complete, changes, None, "baseline"),
        (complete, policy(max_regressions=0, max_pass_drop=0), None, "baseline"),
    ):
        result = evaluate_gate(now, limits, before)
        assert not result["passed"]
        assert all(
            row["value"] is None and reason in row["reason"] for row in result["checks"]
        )


@pytest.mark.parametrize("side", ["baseline", "candidate"])
@pytest.mark.parametrize(
    "change", ["total", "cost", "verdict", "dataset", "case", "threshold", "same-run"]
)
def test_reject_inconsistent_reports_and_incompatible_runs(side, change):
    before, now = report(), report()
    target = now if side == "candidate" else before
    if change == "total":
        target.total += 1
    elif change == "cost":
        target.cost_usd = 0
    elif change == "verdict":
        target.results[0].prediction.output = 0
    elif change == "dataset":
        target.dataset_id = "other"
    elif change == "case":
        target.results[0].case.input = "changed"
    elif change == "threshold":
        target.evaluator_threshold = 1
    else:
        before.id = now.id
    with pytest.raises(ValueError):
        evaluate_gate(now, policy(min_pass=0), before)


@pytest.mark.parametrize(
    "limits",
    [
        {},
        {"max_tokens": None},
        {"max_cost_usd": -1},
        {"min_pass": 1.01},
        {"max_errors": True},
        {"max_regressions": 1.5},
        {"max_pass_drop": float("nan")},
        {"min_coverage": "1"},
        {"max_tokens": 2**53},
        {"unknown": 1},
    ],
)
def test_policy_rejects_bad_limits(limits):
    with pytest.raises(ValueError):
        policy(**limits)


def test_policy_api_versions_and_pinned_checks(capsys, tmp_path):
    path = "/api/quality/policies"
    check = "/api/quality/check"
    with TestClient(app, base_url="http://localhost") as client:
        assert not client.get(path).json()
        draft = {"name": "Strict", "limits": {"min_pass": 1}}
        first = client.post(path, json=draft).json()
        assert first["version"] == 1
        assert client.post(path, json={**draft, "name": "STRICT"}).status_code == 409
        change = {**draft, "previous_id": first["id"], "limits": {"min_pass": 0.5}}
        second = client.post(path, json=change).json()
        assert second["version"] == 2 and second["previous_id"] == first["id"]
        assert client.post(path, json=change).status_code == 409
        assert client.post(path, json={**change, "name": "Other"}).status_code == 422
        assert (
            client.post(path, json={**change, "previous_id": "missing"}).status_code
            == 404
        )
        assert client.get(path).json() == [second, first]
        run = client.post(
            "/api/runs", json={"dataset_id": "demo", "version": "v1"}
        ).json()
        args = {"run_id": run["id"]}
        assert client.post(check, json=args).status_code == 422
        assert (
            client.post(check, json={**args, "policy_id": "missing"}).status_code == 404
        )
        assert (
            client.post(
                check, json={**args, "policy_id": first["id"], "policy": draft}
            ).status_code
            == 422
        )
        assert not client.post(check, json={**args, "policy": draft}).json()["passed"]
        assert not client.post(check, json={**args, "policy_id": first["id"]}).json()[
            "passed"
        ]
        decision = client.post(check, json={**args, "policy_id": second["id"]}).json()
        assert decision["passed"] and decision["policy"]["version"] == 2
        assert client.get(f"/api/runs/{run['id']}").json() == run
        candidate, saved = tmp_path / "run.json", tmp_path / "version.json"
        candidate.write_text(json.dumps(run))
        saved.write_text(json.dumps(second))
        assert (
            main(["--candidate", str(candidate), "--policy", str(saved), "--json", "-"])
            == 0
        )
        assert json.loads(capsys.readouterr().out) == decision
    with TestClient(app, base_url="http://localhost") as client:
        assert client.get(path).json() == [second, first]


def test_cli_markdown_json_and_exit_codes(tmp_path, capsys):
    candidate, base, result, config = (
        tmp_path / f"{name}.json" for name in ("run", "base", "decision", "gate")
    )
    before, now = report(), report([1, 0])
    candidate.write_text(now.model_dump_json())
    base.write_text(before.model_dump_json())
    config.write_text(policy(max_regressions=0).model_dump_json())
    args = [
        "--candidate",
        str(candidate),
        "--policy",
        str(config),
        "--baseline",
        str(base),
    ]
    assert main([*args, "--json", str(result)]) == 1
    assert json.loads(result.read_bytes())["comparison"]["regressions"] == ["1"]
    summary = capsys.readouterr().out
    assert (
        "### FAIL" in summary
        and "Regressions (1)" in summary
        and "private" not in summary
    )
    assert main([*args, "--json", str(candidate)]) == 2
    assert json.loads(candidate.read_bytes())["id"] == now.id
    config.write_text('{"name":"gate","limits":{"max_tokens":2.00000000000000001}}')
    assert main(args) == 2
    config.write_text(policy(min_pass=0.5).model_dump_json())
    assert main(args) == 0
    now.pass_rate = 1
    candidate.write_text(now.model_dump_json())
    assert main(args) == 2
    candidate.write_text('{"output":"private prompt"}')
    assert main(args) == 2
    log = capsys.readouterr()
    assert "private" not in log.err + log.out


def test_recorded_qwen_policy_on_reviewed_data(tmp_path):
    from agent_eval.__main__ import main as score

    data = ROOT / "data"
    for name in ("base", "candidate"):
        assert (
            score(
                [
                    "run",
                    "--dataset",
                    str(data / "internhub.json"),
                    "--predictions",
                    str(data / "current.json"),
                    "--report",
                    str(tmp_path / f"{name}.json"),
                    "--min-pass",
                    "0",
                ]
            )
            == 0
        )
    assert (
        main(
            [
                "--candidate",
                str(tmp_path / "candidate.json"),
                "--baseline",
                str(tmp_path / "base.json"),
                "--policy",
                str(ROOT / ".github" / "quality.json"),
            ]
        )
        == 0
    )
