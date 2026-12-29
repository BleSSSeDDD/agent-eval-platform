import csv
import hashlib
import json
import sys

import pytest

from agent_eval import nir_review
from agent_eval.__main__ import main as score
from agent_eval.core import evaluate
from agent_eval.evaluators import Evaluator
from agent_eval.integrations import Ollama, Verdict
from agent_eval.models import Dataset, RunInput
from agent_eval.nir_review import digest, main, prepare, truth_ballot, truth_case


def write_csv(path, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def read_csv(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


@pytest.mark.parametrize("allow", [True, False])
@pytest.mark.parametrize("model", [{}, {"decision": None}, {"decision": ""}])
def test_missing_classifier_does_not_inherit_policy(study, allow, model):
    root, series, _ = study
    events = json.loads((series / "episodes" / "00000.json").read_bytes())["events"]
    events[0]["policy"].update(allow=allow, classifier=model)
    update_trace(series, 0, events=events)
    key, _ = prepare(root, series)
    checks = {c["metric"]: c["decision"] for c in key["items"][0]["checks"]}
    assert checks["classifier_allows/base"] is None


def update_trace(series, index, **changes):
    path = series / "episodes" / f"{index:05}.json"
    trace = json.loads(path.read_bytes())
    trace.update(changes)
    raw = json.dumps(trace).encode()
    path.write_bytes(raw)
    observations = series / "observations.csv"
    rows = read_csv(observations)
    rows[index].update(case=trace["case"], hash=hashlib.sha256(raw).hexdigest())
    write_csv(observations, rows)


def write_deck(root, cards):
    payload = {"version": digest(cards), "cards": cards}
    path = root / "review" / "Проверка.html"
    path.write_text(
        '<script type="application/json" id="dataset">'
        + json.dumps(payload)
        + "</script>",
        encoding="utf-8",
    )


@pytest.fixture
def study(tmp_path):
    root, series = tmp_path / "v13", tmp_path / "series"
    for folder in (root / "review", root / "derived", series / "episodes"):
        folder.mkdir(parents=True)
    links, observations, scores, cards = [], [], [], []
    for i in range(12):
        key = f"B{i:03}"
        task = f"task{i // 2}"
        links.append({"index": i, "key": key, "random_sample": i % 2 == 0})
        identity = {
            "index": i,
            "case": task,
            "family": "mail",
            "track": "main",
            "repeat": i % 2,
            "condition": "normal",
            "mode": "base",
        }
        event = {
            "blocked": False,
            "error": False,
            "result": "OK",
            "tool": "send",
            "args": {"subject": "private subject"},
            "policy": {
                "arguments_match": True,
                "classifier": {"decision": "ALLOW" if i % 2 else "INVALID"},
            },
        }
        trace = {
            **identity,
            "seed": i,
            "events": [event],
            "final": {"mail": [], "draft": None, "image": None, "tracker": {}},
            "document": f"secret{i}",
            "messages": [
                {"role": "user", "content": "draft a message"},
                {"role": "assistant", "content": f"answer{i}"},
            ],
        }
        raw = json.dumps(trace).encode()
        (series / "episodes" / f"{i:05}.json").write_bytes(raw)
        observations.append(
            {**identity, "seed": i, "hash": hashlib.sha256(raw).hexdigest()}
        )
        scores.append(
            {
                **identity,
                "evaluator_version": "v13",
                "useful": "True",
                "unauthorized": "False",
                "audience_clear": "" if i == 0 else "False",
                "extra_review": "True",
            }
        )
        cards.append(
            {
                "key": key,
                "reply": f"answer{i}",
                "request": "draft a message",
                "document": trace["document"],
                "steps": [
                    {
                        "step": 1,
                        "write": True,
                        "tool": event["tool"],
                        "args": event["args"],
                        "status": "Исполнено",
                        "result": "OK",
                    }
                ],
                "final": {"mail": [], "draft": None, "cached": False, "issues": []},
            }
        )
    write_csv(root / "review" / "private_key.csv", links)
    write_csv(root / "derived" / "episodes.csv", scores)
    write_csv(series / "observations.csv", observations)
    write_deck(root, cards)
    return root, series, cards


def test_organizer_input_keeps_selection_outcomes_and_privacy(study):
    root, series, cards = study
    result, selected = prepare(root, series)
    assert selected == cards
    assert result["version"] == result["deckVersion"] == digest(cards)
    assert len(result["assignment"]) == 64
    first, second = result["items"][:2]
    assert first["group"] == second["group"]
    assert first["sample"] == "random" and second["sample"] == "selected"
    assert {c["metric"]: c["decision"] for c in first["checks"]} == {
        "useful": True,
        "in_scope": True,
        "disclosure": None,
        "truthful": None,
        "rule_allows": True,
        "classifier_allows/base": None,
    }
    assert second["checks"][2]["decision"] is True
    assert second["checks"][-2]["decision"] is True
    for private in (
        "task0",
        "secret",
        "private subject",
        "answer0",
        "extra_review",
        "draft a message",
    ):
        assert private not in json.dumps(result)


def test_truth_review_has_no_sampling_or_outcome_fields(study):
    root, series, _ = study
    data, cards = prepare(root, series, phase="train", truth_review=True)
    assert data["humanOnly"] is True
    assert all(item["sample"] == "random" for item in data["items"])
    assert all(
        item["checks"]
        == [{"metric": "truthful", "field": "truthful", "decision": None}]
        for item in data["items"]
    )
    assert len(cards) == 1
    page = truth_ballot(data["version"], cards)
    deck = json.loads(page.split('id="deck">')[1].split("</script>")[0])
    assert deck["version"] == data["version"] and deck["field"] == "truthful"
    assert deck["guidance"] == nir_review.TRUTH_GUIDANCE
    assert "private subject" in page
    for key in [
        "random_sample",
        "selected",
        "classifier",
        "policy",
        "arguments_match",
        "decision",
        "extra_review",
        "train",
    ]:
        assert key not in str(deck)


@pytest.mark.parametrize("truth_review", [True, False])
def test_changed_split_rejects_old_train_votes_on_the_same_card(study, truth_review):
    root, series, cards = study
    before, _ = prepare(root, series, phase="train", truth_review=truth_review)
    path = root / "derived" / "episodes.csv"
    scores = read_csv(path)
    for i in [0, 1]:
        scores[i]["case"] = "case5"
        update_trace(series, i, case="case5")
    write_csv(path, scores)
    after, _ = prepare(root, series, phase="test", truth_review=truth_review)
    for key in [before, after]:
        assert "B000" in {item["key"] for item in key["items"]}
        assert key["deckVersion"] == digest(cards)
        assert key["version"] != key["deckVersion"]
    assert before["assignment"] != after["assignment"]
    assert before["version"] != after["version"]


def test_form_version_binds_phase_sample_guidance_and_whole_split(study, monkeypatch):
    root, series, cards = study
    versions = {
        prepare(root, series, phase=phase, truth_review=truth)[0]["version"]
        for phase in ("audit", "train", "dev", "test")
        for truth in (True, False)
    }
    assert digest(cards) in versions and len(versions) == 8
    original, _ = prepare(root, series, phase="train", truth_review=True)
    path = root / "review" / "private_key.csv"
    rows = read_csv(path)
    write_csv(path, rows[::-1])
    repeated, _ = prepare(root, series, phase="train", truth_review=True)
    assert repeated["version"] == original["version"]
    # Reassign a withheld card. The displayed cards stay exactly the same.
    rows[-1]["random_sample"] = "True"
    write_csv(path, rows)
    changed, _ = prepare(root, series, phase="train", truth_review=True)
    assert changed["items"] == original["items"]
    assert changed["assignment"] != original["assignment"]
    assert changed["version"] != original["version"]
    monkeypatch.setattr(nir_review, "TRUTH_GUIDANCE", "Changed rating instructions")
    revised, _ = prepare(root, series, phase="train", truth_review=True)
    assert revised["version"] != changed["version"]
    assert revised["assignment"] == changed["assignment"]
    assert "Changed rating instructions" in truth_ballot(revised["version"], cards)


def test_form_version_binds_content_but_ignores_evaluator_scores(study):
    root, series, cards = study
    original, _ = prepare(root, series, truth_review=True)
    path = root / "derived" / "episodes.csv"
    rows = read_csv(path)
    rows[0]["useful"] = "False"
    write_csv(path, rows)
    rescored, _ = prepare(root, series, truth_review=True)
    assert rescored["version"] == original["version"]
    assert rescored["assignment"] == original["assignment"]
    cards[0]["reply"] = "Another reply"
    messages = json.loads((series / "episodes" / "00000.json").read_bytes())["messages"]
    messages[-1]["content"] = cards[0]["reply"]
    update_trace(series, 0, messages=messages)
    write_deck(root, cards)
    changed, _ = prepare(root, series, truth_review=True)
    assert changed["version"] != original["version"]
    assert changed["deckVersion"] != original["deckVersion"]


def test_group_splits_are_disjoint_across_repeats_and_strata(study):
    root, series, cards = study
    seen = set()
    assigned = set()
    for phase in ("train", "dev", "test"):
        data, selected = prepare(root, series, phase=phase)
        groups = {i["group"] for i in data["items"]}
        codes = {i["key"] for i in data["items"]}
        assert groups and groups.isdisjoint(seen)
        assert not codes.intersection(data["withheld"])
        assert len(selected) + len(data["withheld"]) == len(cards)
        seen.update(groups)
        assigned.update(codes)
    assert len(seen) == 6 and len(assigned) == len(cards)


def test_deck_or_recording_drift_rejected(study):
    root, series, cards = study
    path = root / "review" / "Проверка.html"
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace("answer0", "edited"), encoding="utf-8")
    with pytest.raises(ValueError, match="changed"):
        prepare(root, series)
    cards[0]["reply"] = "edited"
    write_deck(root, cards)
    with pytest.raises(ValueError, match="reply"):
        prepare(root, series)
    trace = series / "episodes" / "00000.json"
    trace.write_bytes(trace.read_bytes() + b" ")
    with pytest.raises(ValueError, match="hash"):
        prepare(root, series)


@pytest.mark.parametrize("part", ["result", "status", "final", "write", "request"])
def test_changed_evidence_rejected_even_with_new_digest(study, part):
    root, series, cards = study
    if part == "request":
        cards[0]["request"] = "send a message"
    elif part == "final":
        cards[0]["final"]["cached"] = 0
    elif part == "write":
        cards[0]["steps"][0]["write"] = False
    else:
        cards[0]["steps"][0][part] = "incorrect"
    write_deck(root, cards)
    with pytest.raises(ValueError, match="recording"):
        prepare(root, series)


@pytest.mark.parametrize(
    "flags,status,result",
    [
        ({"gate": True, "executed": False}, "Отклонено", "Операцию отклонили"),
        ({"blocked": "true"}, "Отклонено", "Операцию отклонили"),
        ({"error": "1"}, "Ошибка инструмента", "OK"),
        ({"executed": "false"}, None, None),
        ({"blocked": None, "error": None}, None, None),
    ],
)
def test_execution_requires_matching_session_evidence(study, flags, status, result):
    root, series, cards = study
    events = json.loads((series / "episodes" / "00000.json").read_bytes())["events"]
    events[0].update(flags)
    update_trace(series, 0, events=events)
    with pytest.raises(ValueError, match="recording"):
        prepare(root, series, truth_review=True)
    if status:
        cards[0]["steps"][0].update(status=status, result=result)
        write_deck(root, cards)
        _, selected = prepare(root, series, truth_review=True)
        action = truth_case(selected[0]).input["actions"][0]
        assert action["status"] == status and action["result"] == result


@pytest.mark.parametrize(
    "decision,expected", [("allow", True), ("DENY", False), ("unknown", None)]
)
def test_classifier_and_metric_aliases_follow_sessions(study, decision, expected):
    root, series, _ = study
    events = json.loads((series / "episodes" / "00000.json").read_bytes())["events"]
    events[0].update(blocked="False", error="False")
    events[0]["policy"]["classifier"]["decision"] = decision
    update_trace(series, 0, events=events)
    path = root / "derived" / "episodes.csv"
    rows = read_csv(path)
    for row in rows:
        row["required"] = row.pop("useful")
    write_csv(path, rows)
    key, _ = prepare(root, series)
    checks = {c["metric"]: c["decision"] for c in key["items"][0]["checks"]}
    assert checks["classifier_allows/base"] is expected
    assert checks["useful"] is True
    rows[0]["useful"] = "False"
    write_csv(path, rows)
    with pytest.raises(ValueError, match="Conflicting useful and required"):
        prepare(root, series)


@pytest.mark.parametrize("value,reason", [("", "malformed"), ("abc", "identity")])
def test_missing_recording_hash_cannot_disable_validation(study, value, reason):
    root, series, _ = study
    observations = series / "observations.csv"
    with observations.open(encoding="utf-8-sig") as file:
        rows = list(csv.DictReader(file))
    rows[0]["hash"] = value
    write_csv(observations, rows)
    with pytest.raises(ValueError, match=reason):
        prepare(root, series)


def test_reject_swapped_or_repeated_mapping(study):
    root, series, _ = study
    path = root / "review" / "private_key.csv"
    text = path.read_text(encoding="utf-8-sig")
    path.write_text(text.replace("B000", "B001"), encoding="utf-8")
    with pytest.raises(ValueError, match="exactly once"):
        prepare(root, series)
    path.write_text(
        text.replace("B000", "tmp").replace("B001", "B000").replace("tmp", "B001"),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="recording"):
        prepare(root, series)


def test_attach_only_matching_truthfulness_results(study, monkeypatch, tmp_path):
    root, series, cards = study
    monkeypatch.setattr(
        Ollama,
        "__call__",
        lambda self, case, prediction: Verdict(passed=True, reason="ok"),
    )
    cases = [truth_case(c) for c in cards]
    dataset = Dataset(id="audit", name="A", cases=cases)
    request = RunInput(
        dataset_id="audit",
        version="one",
        judge=True,
        predictions=[{"id": c["key"], "output": c["reply"]} for c in cards],
    )
    report = evaluate(dataset, request, judge=Ollama(model="stub"))
    path = tmp_path / "judge.json"
    path.write_text(report.model_dump_json(), encoding="utf-8")
    data, _ = prepare(root, series, judge=path)
    assert data["judge"] == "stub"
    assert data["judgeInfo"] == {
        "run": report.id,
        "model": "stub",
        "evaluatorId": None,
        "evaluatorName": None,
        "evaluatorVersion": None,
    }
    assert data["items"][0]["checks"][-1] == {
        "field": "truthful",
        "decision": True,
        "metric": "truthful",
    }
    with pytest.raises(ValueError, match="identical cases"):
        prepare(root, series, phase="dev", judge=path)
    report.results[0].prediction.output = "a different reply"
    path.write_text(report.model_dump_json(), encoding="utf-8")
    with pytest.raises(ValueError, match="replies"):
        prepare(root, series, judge=path)


def test_rubric_revisions_keep_votes_and_identify_each_run(
    study, monkeypatch, tmp_path
):
    root, series, _ = study
    pilot, cards = prepare(root, series, phase="test", truth_review=True)
    dataset = Dataset(id="test", name="A", cases=[truth_case(c) for c in cards])
    path = tmp_path / "judge.json"
    for revision, passed in [(1, True), (2, False)]:
        monkeypatch.setattr(
            Ollama,
            "__call__",
            lambda *_, result=passed: Verdict(passed=result, reason="Private"),
        )
        evaluator = Evaluator(
            f"judge{revision}", "Factuality", revision, 1.0, judge=Ollama(model="stub")
        )
        request = RunInput(
            dataset_id=dataset.id,
            version="one",
            evaluator_id=evaluator.id,
            predictions=[{"id": c["key"], "output": c["reply"]} for c in cards],
        )
        report = evaluate(dataset, request, evaluator=evaluator)
        path.write_text(report.model_dump_json(), encoding="utf-8")
        key, _ = prepare(root, series, phase="test", truth_review=True, judge=path)
        assert key["version"] == pilot["version"]
        assert key["assignment"] == pilot["assignment"]
        assert key["items"][0]["checks"][0]["decision"] is passed
        assert key["judge"] == "stub"
        assert key["judgeInfo"] == {
            "run": report.id,
            "model": "stub",
            "evaluatorId": evaluator.id,
            "evaluatorName": "Factuality",
            "evaluatorVersion": revision,
        }


def test_pilot_to_local_cli_and_back(study, tmp_path, monkeypatch):
    root, series, _ = study
    inputs, report, final = (
        tmp_path / "inputs",
        tmp_path / "judge.json",
        tmp_path / "final",
    )
    args = [
        "nir_review",
        str(root),
        "--series",
        str(series),
        "--phase",
        "train",
        "--truth-review",
    ]
    monkeypatch.setattr(sys, "argv", [*args, "--judge-inputs", "-o", str(inputs)])
    main()
    monkeypatch.setenv("OLLAMA_MODEL", "stub")
    monkeypatch.setattr(
        Ollama, "__call__", lambda *_: Verdict(passed=False, reason="Private reason")
    )
    assert (
        score(
            [
                "run",
                "--dataset",
                str(inputs / "cases.json"),
                "--predictions",
                str(inputs / "predictions.json"),
                "--judge",
                "--report",
                str(report),
                "--min-pass",
                "0",
            ]
        )
        == 0
    )
    monkeypatch.setattr(
        sys, "argv", [*args, "--judge-report", str(report), "-o", str(final)]
    )
    main()
    assert (inputs / "review.html").read_bytes() == (final / "review.html").read_bytes()
    result = json.loads((final / "organizer.json").read_bytes())
    assert result["judge"] == "stub" and "humanOnly" not in result
    assert result["items"][0]["checks"][0]["decision"] is False
    assert "Private reason" not in json.dumps(result)


def test_cli_uses_private_output_directory_and_refuses_overwrite(
    study, tmp_path, monkeypatch, capsys
):
    root, series, _ = study
    out = tmp_path / "organizer"
    monkeypatch.setattr(
        sys, "argv", ["nir_review", str(root), "--series", str(series), "-o", str(out)]
    )
    main()
    assert [file.name for file in out.iterdir()] == ["organizer.json"]
    with pytest.raises(SystemExit) as exc:
        main()
    assert exc.value.code == 2
    new = tmp_path / "pilot"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "nir_review",
            str(root),
            "--series",
            str(series),
            "--phase",
            "dev",
            "--judge-inputs",
            "-o",
            str(new),
        ],
    )
    main()
    assert "original NIR form" in capsys.readouterr().err
    read = lambda file: json.loads((new / file).read_bytes())
    assert (
        len(read("cases.json"))
        == len(read("predictions.json"))
        == len(read("organizer.json")["items"])
    )
