import json
from collections import Counter
from collections.abc import Iterable
from datetime import UTC, datetime
from hashlib import sha256
from math import ceil, fsum
from uuid import uuid4

import httpx
from pydantic import ValidationError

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


def vacancy_counts(value) -> Counter:
    def norm(text: str):
        return text.strip().casefold()

    return Counter(
        (
            norm(item.company_name),
            norm(item.position_name),
            item.min_salary,
            norm(item.location),
            norm(item.application_deadline),
            tuple(sorted(map(norm, item.tech_stack))),
        )
        for item in vacancies.validate_python(value, extra="ignore")
    )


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


def check(case: Case, prediction: Prediction, judge=None) -> Result:
    output_ok, calls_ok = deterministic(case, prediction)
    judge_ok = judge_error = reason = None
    if judge and prediction.error is None:
        try:
            verdict = judge(case, prediction)
            judge_ok, reason = verdict.passed, verdict.reason
        except httpx.HTTPStatusError as exc:
            judge_error = f"Ollama judge returned HTTP {exc.response.status_code}"
        except (httpx.HTTPError, httpx.InvalidURL) as exc:
            judge_error = f"Ollama judge failed ({type(exc).__name__})"

    # A model's opinion cannot override a deterministic check.
    correct = judge_ok if case.match == "judge" else output_ok
    return Result(
        case=case.model_copy(deep=True),
        prediction=prediction.model_copy(deep=True),
        output_ok=output_ok,
        calls_ok=calls_ok,
        judge_ok=judge_ok,
        judge_error=judge_error,
        reason=reason,
        error=prediction.error,
        passed=correct is True and calls_ok is not False,
    )


def calibrate(results: list[Result]) -> Calibration:
    counts = Counter((item.human_ok, item.judge_ok) for item in results)
    tp, fp = counts[True, True], counts[False, True]
    tn, fn = counts[False, False], counts[True, False]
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
    return result.error is None and (result.case.match != "judge" or result.judge_ok is not None)


def validate_baseline(cases: list[Case], judge_model: str | None, baseline: Report) -> None:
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
        correct = row.judge_ok if row.case.match == "judge" else output
        judged = judge_model is not None and row.error is None
        if (
            row.case.id != row.prediction.id
            or row.error != row.prediction.error
            or row.output_ok != output
            or row.calls_ok != calls
            or row.passed != (correct is True and calls is not False)
            or (row.case.match == "judge" and judge_model is None)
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


def compare(results: list[Result], judge_model: str | None, baseline: Report) -> Comparison:
    validate_baseline([r.case for r in results], judge_model, baseline)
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


def evaluate(
    dataset: Dataset, request: RunInput, baseline: Report | None = None, judge=None
) -> Report:
    if request.judge != (judge is not None) or (
        not judge and any(case.match == "judge" for case in dataset.cases)
    ):
        raise ValueError("enable a configured Ollama judge for this run")

    if request.dataset_id != dataset.id:
        raise ValueError("request and dataset IDs differ")
    if request.baseline_id and (not baseline or request.baseline_id != baseline.id):
        raise ValueError("request and baseline IDs differ")
    model = judge.model if judge else None
    if baseline:
        validate_baseline(dataset.cases, model, baseline)

    if request.predictions is None:
        if dataset.id != "demo" or request.version not in {"v1", "v2"}:
            raise ValueError("predictions are required outside the v1/v2 demo")
        from .demo import predict

        items = [predict(case, request.version) for case in dataset.cases]
    else:
        items = request.predictions

    by_id = match_predictions(dataset.cases, items)
    results = [check(case, by_id[case.id], judge) for case in dataset.cases]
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
        results=results,
        calibration=calibrate(results),
        baseline_id=baseline.id if baseline else None,
        **diff.model_dump(),
        **usage(items),
    )
