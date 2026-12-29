import json
from collections import Counter
from collections.abc import Iterable
from datetime import UTC, datetime
from hashlib import sha256
from math import ceil, fsum
from uuid import uuid4

import httpx
from pydantic import ValidationError

from .integrity import validate_usage
from .models import (
    Calibration,
    Case,
    Comparison,
    Dataset,
    Prediction,
    Report,
    Result,
    RunInput,
    vacancies,
)


def canonical(value) -> str:
    # Plain Python equality conflates True with 1 and False with 0.
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False)


def case_fingerprint(cases: Iterable[Case]) -> str:
    # Keep dataset identity consistent with comparison, regardless of file and case order.
    content = canonical({case.id: case.model_dump() for case in cases})
    return sha256(content.encode("utf-8")).hexdigest()


def vacancy_keys(value):
    def norm(text: str):
        return text.strip().casefold()

    return [
        (
            norm(item.company_name),
            norm(item.position_name),
            item.min_salary,
            norm(item.location),
            norm(item.application_deadline),
            tuple(sorted(map(norm, item.tech_stack))),
        )
        for item in vacancies.validate_python(value, extra="ignore")
    ]


def vacancy_counts(value) -> Counter:
    return Counter(vacancy_keys(value))


def deterministic(case: Case, prediction: Prediction) -> tuple[bool | None, bool | None]:
    if prediction.error is not None:
        return None, None

    def calls(items):
        keys = [canonical(item.model_dump()) for item in items]
        return keys if case.ordered else Counter(keys)

    calls_ok = None if case.calls is None else calls(case.calls) == calls(prediction.calls)
    output_ok = None
    if case.match == "exact":
        output_ok = canonical(case.expected) == canonical(prediction.output)
    elif case.match == "vacancies":
        try:
            output_ok = vacancy_counts(case.expected) == vacancy_counts(prediction.output)
        except ValidationError:
            output_ok = False
    return output_ok, calls_ok


def check(case: Case, prediction: Prediction, judge=None, *, evaluator=None) -> Result:
    output_ok, calls_ok = deterministic(case, prediction)
    judge_ok = judge_error = reason = score = None
    if evaluator and prediction.error is None:
        try:
            score, reason = evaluator.score(case, prediction)
            judge_ok = score >= evaluator.threshold
        except Exception:  # noqa: BLE001 - never disclose third-party exceptions or inputs
            judge_error = "Evaluator failed. Check the selected model or metric."
    elif judge and prediction.error is None:
        try:
            verdict = judge(case, prediction)
            judge_ok, reason = verdict.passed, verdict.reason
        except httpx.HTTPStatusError as exc:
            judge_error = f"Ollama judge returned HTTP {exc.response.status_code}"
        except (httpx.HTTPError, httpx.InvalidURL) as exc:
            judge_error = f"Ollama judge failed ({type(exc).__name__})"

    # An explicit evaluator replaces the output criterion. An advisory judge
    # never overrides deterministic checks. Tool expectations always apply.
    correct = judge_ok if evaluator or case.match == "judge" else output_ok
    return Result(
        case=case.model_copy(deep=True),
        prediction=prediction.model_copy(deep=True),
        output_ok=output_ok,
        calls_ok=calls_ok,
        judge_ok=judge_ok,
        judge_error=judge_error,
        evaluator_id=evaluator.id if evaluator else None,
        metric_score=score,
        reason=reason,
        error=prediction.error,
        passed=correct is True and calls_ok is not False,
    )


def calibrate(results: list[Result]) -> Calibration:
    counts = Counter((item.human_ok, item.judge_ok) for item in results)
    return calibration_from_counts(counts)


def calibration_from_counts(counts) -> Calibration:
    # Each key is (human, evaluator). Missing verdicts are not disagreements.
    tp, fp, tn, fn = (counts.get(pair, 0) for pair in [(1, 1), (0, 1), (0, 0), (1, 0)])
    return Calibration(
        tp=tp,
        fp=fp,
        tn=tn,
        fn=fn,
        precision=tp / (tp + fp) if tp + fp else None,
        recall=tp / (tp + fn) if tp + fn else None,
        f1=2 * tp / (2 * tp + fp + fn) if tp + fp + fn else None,
    )


def comparable(result: Result) -> bool:
    # A missing advisory judgement does not invalidate an exact check.
    required = result.evaluator_id is not None or result.case.match == "judge"
    return result.error is None and (not required or result.judge_ok is not None)


def validate_baseline(
    cases: list[Case], judge_model: str | None, baseline: Report, evaluator_id: str | None = None
) -> None:
    if evaluator_id != baseline.evaluator_id:
        raise ValueError("comparison requires identical evaluator versions")
    metadata = (baseline.evaluator_threshold, baseline.evaluator_name, baseline.evaluator_version)
    if any((value is None) != (evaluator_id is None) for value in metadata):
        raise ValueError("inconsistent baseline evaluator")
    if baseline.evaluator_threshold == 0:
        raise ValueError("baseline evaluator threshold must be greater than zero")
    if (
        judge_model != baseline.judge_model
        or len(cases) != len(baseline.results)
        or len({r.case.id for r in baseline.results}) != len(cases)
        or case_fingerprint(cases) != case_fingerprint(r.case for r in baseline.results)
    ):
        raise ValueError("comparison requires identical cases and judge model")

    # A baseline can be supplied as an external JSON file. Verify its evidence
    # without running an agent or asking the judge a second time.
    for row in baseline.results:
        output, calls = deterministic(row.case, row.prediction)
        correct = row.judge_ok if evaluator_id or row.case.match == "judge" else output
        judged = (judge_model is not None or evaluator_id is not None) and row.error is None
        has_score = evaluator_id is not None and row.judge_ok is not None
        if (
            row.case.id != row.prediction.id
            or row.evaluator_id != evaluator_id
            or has_score != (row.metric_score is not None)
            or (has_score and (row.metric_score >= baseline.evaluator_threshold) != row.judge_ok)
            or row.error != row.prediction.error
            or row.output_ok != output
            or row.calls_ok != calls
            or row.passed != (correct is True and calls is not False)
            or (row.case.match == "judge" and judge_model is None and evaluator_id is None)
            or judged != (row.judge_ok is not None or row.judge_error is not None)
            or (row.judge_error is not None and row.judge_ok is not None)
        ):
            raise ValueError(f"inconsistent baseline evidence for case {row.case.id}")
    total = len(baseline.results)
    passed = sum(row.passed for row in baseline.results)
    errors = sum(row.error is not None or row.judge_error is not None for row in baseline.results)
    if (
        not total
        or baseline.total != total
        or baseline.passed != passed
        or baseline.errors != errors
        or baseline.pass_rate != passed / total
        or baseline.scored not in (None, sum(map(comparable, baseline.results)))
        or baseline.calibration != calibrate(baseline.results)
    ):
        raise ValueError("inconsistent baseline totals")
    if baseline.gate_passed and (
        baseline.pass_rate < baseline.min_pass or errors or baseline.regressions
    ):
        raise ValueError("inconsistent baseline gate")
    validate_usage(baseline)


def _difference(results: list[Result], baseline: Report) -> Comparison:
    previous = {row.case.id: row for row in baseline.results}
    changes = Comparison(regressions=[], improvements=[])
    for row in results:
        prior = previous[row.case.id]
        if not comparable(row) or not comparable(prior):
            changes.excluded.append(row.case.id)
        elif prior.passed != row.passed:
            (changes.improvements if row.passed else changes.regressions).append(row.case.id)
    changes.regressions.sort()
    changes.improvements.sort()
    changes.excluded.sort()
    return changes


def compare(
    results: list[Result], judge_model: str | None, baseline: Report, evaluator_id: str | None = None
) -> Comparison:
    if any(r.evaluator_id != evaluator_id for r in results):
        raise ValueError("inconsistent evaluator versions")
    validate_baseline([r.case for r in results], judge_model, baseline, evaluator_id)
    return _difference(results, baseline)


def match_predictions(cases: list[Case], items: list[Prediction]) -> dict[str, Prediction]:
    expected = {case.id for case in cases}
    counts = Counter(item.id for item in items)
    problems = []
    for label, keys in (
        ("missing", expected - counts.keys()),
        ("unexpected", counts.keys() - expected),
        ("duplicate", {key for key, count in counts.items() if count > 1}),
    ):
        if keys:
            sample = ", ".join(sorted(keys)[:10])
            rest = f" (+{len(keys) - 10} more)" if len(keys) > 10 else ""
            problems.append(f"{label} [{sample}]{rest}")
    if problems:
        raise ValueError("provide exactly one prediction per case id. " + ". ".join(problems))
    return {item.id: item for item in items}


def usage(predictions: list[Prediction]) -> dict:
    def total(field):
        values = [getattr(item, field) for item in predictions]
        if None not in values:
            return fsum(values) if field == "cost_usd" else sum(values)

    latency = [item.latency_ms for item in predictions]
    avg = p95 = None
    if None not in latency:
        avg = fsum(latency) / len(latency)
        p95 = sorted(latency)[ceil(0.95 * len(latency)) - 1]
    return {
        "avg_latency_ms": avg,
        "p95_latency_ms": p95,
        "cost_usd": total("cost_usd"),
        "input_tokens": total("input_tokens"),
        "output_tokens": total("output_tokens"),
    }


def preflight(dataset: Dataset, baseline: Report | None, judge=None, evaluator=None):
    if evaluator and judge:
        raise ValueError("choose either an evaluator or the default judge")
    if not judge and not evaluator and any(case.match == "judge" for case in dataset.cases):
        raise ValueError("enable a configured Ollama judge for this run")
    model = evaluator.model if evaluator else judge.model if judge else None
    if baseline:
        if baseline.dataset_id != dataset.id:
            raise ValueError("comparison requires identical cases and dataset IDs")
        validate_baseline(dataset.cases, model, baseline, evaluator.id if evaluator else None)
        if evaluator and (
            baseline.evaluator_threshold != evaluator.threshold
            or baseline.evaluator_name != evaluator.name
            or baseline.evaluator_version != evaluator.version
        ):
            raise ValueError("inconsistent baseline evaluator metadata")
    return model


def evaluate(
    dataset: Dataset, request: RunInput, baseline: Report | None = None, judge=None, *, evaluator=None
) -> Report:
    if request.judge != (judge is not None):
        raise ValueError("enable a configured Ollama judge for this run")
    if request.evaluator_id != (evaluator.id if evaluator else None):
        raise ValueError("request and evaluator IDs differ")

    if request.dataset_id != dataset.id:
        raise ValueError("request and dataset IDs differ")
    if request.baseline_id and (not baseline or request.baseline_id != baseline.id):
        raise ValueError("request and baseline IDs differ")
    model = preflight(dataset, baseline, judge, evaluator)

    if request.predictions is None:
        if dataset.id != "demo" or request.version not in {"v1", "v2"}:
            raise ValueError("predictions are required outside the v1/v2 demo")
        from .demo import predict

        items = [predict(case, request.version) for case in dataset.cases]
    else:
        items = request.predictions

    by_id = match_predictions(dataset.cases, items)
    results = [check(case, by_id[case.id], judge, evaluator=evaluator) for case in dataset.cases]
    return assemble_report(dataset, request, baseline, model, results, evaluator=evaluator)


def assemble_report(
    dataset: Dataset,
    request: RunInput,
    baseline: Report | None,
    model: str | None,
    results: list[Result],
    *,
    evaluator=None,
) -> Report:
    """Summarize checked cases after preflight, without invoking the judge again."""
    if len(results) != len(dataset.cases) or any(
        case.id != result.case.id or case.id != result.prediction.id
        for case, result in zip(dataset.cases, results, strict=True)
    ):
        raise ValueError("checked results must follow dataset order")
    if request.evaluator_id != (evaluator.id if evaluator else None) or any(
        row.evaluator_id != request.evaluator_id for row in results
    ):
        raise ValueError("inconsistent evaluator versions")
    items = [result.prediction for result in results]
    passed = sum(item.passed for item in results)
    errors = sum(item.error is not None or item.judge_error is not None for item in results)
    rate = passed / len(results)
    diff = (
        _difference(results, baseline) if baseline else Comparison(regressions=[], improvements=[])
    )
    return Report(
        id=uuid4().hex,
        created_at=datetime.now(UTC),
        dataset_id=dataset.id,
        version=request.version,
        total=len(results),
        passed=passed,
        scored=sum(map(comparable, results)),
        pass_rate=rate,
        min_pass=request.min_pass,
        errors=errors,
        gate_passed=rate >= request.min_pass and not diff.regressions and not errors,
        judge_model=model,
        evaluator_id=request.evaluator_id,
        evaluator_name=evaluator.name if evaluator else None,
        evaluator_version=evaluator.version if evaluator else None,
        evaluator_threshold=evaluator.threshold if evaluator else None,
        results=results,
        calibration=calibrate(results),
        baseline_id=baseline.id if baseline else None,
        **diff.model_dump(),
        **usage(items),
    )
