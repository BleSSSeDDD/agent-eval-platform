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


def check(case: Case, prediction: Prediction, judge=None) -> Result:
    calls_ok = output_ok = judge_ok = judge_error = reason = None
    if not prediction.error:
        if case.calls is not None:

            def calls(items):
                keys = [canonical(item.model_dump()) for item in items]
                return keys if case.ordered else Counter(keys)

            calls_ok = calls(case.calls) == calls(prediction.calls)
        if case.match == "exact":
            output_ok = canonical(case.expected) == canonical(prediction.output)
        elif case.match == "vacancies":
            try:
                output_ok = vacancy_counts(case.expected) == vacancy_counts(prediction.output)
            except ValidationError:
                output_ok = False
        if judge:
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
        case=case,
        prediction=prediction,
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


def compare(results: list[Result], judge_model: str | None, baseline: Report) -> Comparison:
    if judge_model != baseline.judge_model or case_fingerprint(
        r.case for r in results
    ) != case_fingerprint(r.case for r in baseline.results):
        raise ValueError("comparison requires identical cases and judge model")

    previous = {r.case.id for r in baseline.results if r.passed}
    current = {r.case.id for r in results if r.passed}
    return Comparison(
        regressions=sorted(previous - current), improvements=sorted(current - previous)
    )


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

    if request.predictions is None:
        if dataset.id != "demo" or request.version not in {"v1", "v2"}:
            raise ValueError("predictions are required outside the v1/v2 demo")
        from .demo import predict

        items = [predict(case, request.version) for case in dataset.cases]
    else:
        items = request.predictions

    by_id = {item.id: item for item in items}
    if len(by_id) != len(items) or by_id.keys() != {case.id for case in dataset.cases}:
        raise ValueError("provide exactly one prediction per case id")

    results = [check(case, by_id[case.id], judge) for case in dataset.cases]
    passed = sum(item.passed for item in results)
    errors = sum(item.error is not None or item.judge_error is not None for item in results)
    rate = passed / len(results)
    model = judge.model if judge else None
    diff = (
        compare(results, model, baseline)
        if baseline
        else Comparison(regressions=[], improvements=[])
    )
    return Report(
        id=uuid4().hex,
        created_at=datetime.now(UTC),
        dataset_id=dataset.id,
        version=request.version,
        total=len(results),
        passed=passed,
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
