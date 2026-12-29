"""Case-level trace inspection. Only the selected row's payload leaves storage."""

import json
from collections import defaultdict, deque
from typing import Literal

from fastapi import APIRouter, Query, Request, Response

from . import pages
from .core import canonical
from .models import Key, Result

router = APIRouter(prefix="/api/traces", tags=["Traces"])


def _pretty(value):
    # Keep 1.0 distinct from 1 and preserve integer IDs beyond JS precision.
    return json.dumps(value, indent=2, ensure_ascii=False, sort_keys=True)


def _pair_calls(expected, actual, ordered):
    if ordered:
        return [i if i < len(expected) else None for i in range(len(actual))]

    # Reserve exact matches before pairing the remaining calls by name.
    # A mismatch early in a trace must not consume a later exact duplicate.
    available = defaultdict(deque)
    for i, call in enumerate(expected):
        available[canonical(call.model_dump())].append(i)
    indices = []
    for call in actual:
        matches = available[canonical(call.model_dump())]
        indices.append(matches.popleft() if matches else None)
    remaining = defaultdict(deque)
    used = set(indices)
    for i, call in enumerate(expected):
        if i not in used:
            remaining[call.name].append(i)
    for i, index in enumerate(indices):
        matches = remaining[actual[i].name]
        if index is None and matches:
            indices[i] = matches.popleft()
    return indices


def call_details(row: Result):
    prediction = row.prediction
    expected = row.case.calls or []
    indices = _pair_calls(expected, prediction.calls, row.case.ordered)
    for i, index in enumerate(indices):
        actual = prediction.calls[i]
        detail = {
            "index": i,
            "name": actual.name,
            "arguments": _pretty(actual.arguments),
            "latency_ms": prediction.call_latencies_ms[i]
            if prediction.call_latencies_ms
            else None,
        }
        if index is None:
            detail["status"] = "unchecked" if row.case.calls is None else "extra"
        else:
            target = expected[index]
            left, right = target.arguments, actual.arguments
            changed = sorted(
                k
                for k in left.keys() | right.keys()
                if k not in left
                or k not in right
                or canonical(left[k]) != canonical(right[k])
            )
            status = "changed" if changed else "matched"
            detail.update(
                expected_index=index,
                expected_name=target.name,
                expected=_pretty(left),
                changed=changed,
                status="wrong_tool" if target.name != actual.name else status,
            )
        yield detail
    used = set(indices)
    for i, target in enumerate(expected):
        if i not in used:
            yield {
                "status": "missing",
                "expected_index": i,
                "expected_name": target.name,
                "expected": _pretty(target.arguments),
            }


def trace_details(row: Result):
    prediction = row.prediction
    spans = []
    for item in prediction.spans or []:
        node = item.model_dump(exclude={"input", "output"})
        for field in ("input", "output"):
            if field in item.model_fields_set:
                node[field] = _pretty(getattr(item, field))
        spans.append(node)
    return {
        "id": row.case.id,
        "input": _pretty(row.case.input),
        "expected": _pretty(row.case.expected),
        "output": None if row.error else _pretty(prediction.output),
        "ordered": row.case.ordered,
        "match": row.case.match,
        "calls": list(call_details(row)),
        "spans": spans,
        **prediction.model_dump(
            include={"latency_ms", "cost_usd", "input_tokens", "output_tokens"}
        ),
        **row.model_dump(
            include={
                "passed",
                "error",
                "output_ok",
                "calls_ok",
                "judge_ok",
                "judge_error",
                "metric_score",
                "reason",
            }
        ),
    }


@router.get("/{run_id}")
def inspect_trace(
    request: Request,
    response: Response,
    run_id: Key,
    case_id: Key | None = None,
    offset: int = Query(0, ge=0),
    limit: int = Query(30, ge=1, le=100),
    q: str = Query("", max_length=96),
    filter: Literal["all", "failed", "errors"] = "all",
):
    response.headers["Cache-Control"] = "no-store"
    store = getattr(request.state, "store", request.app.state.store)
    with store.session() as sql:
        pages.read_header(sql, run_id)
        where = " FROM eval_results WHERE run_id=?"
        args = [run_id]
        if filter == "failed":
            where += " AND passed=0"
        if filter == "errors":
            where += " AND (model_error=1 OR judge_error=1)"
        if q:
            where += " AND LOWER(case_id) LIKE ? ESCAPE '!'"
            term = q.lower().replace("!", "!!").replace("_", "!_").replace("%", "!%")
            args.append(f"%{term}%")
        count = sql("SELECT COUNT(*)" + where, args).fetchone()[0]
        if case_id is not None:
            focus = sql(
                "SELECT ordinal" + where + " AND case_id=?", (*args, case_id)
            ).fetchone()
            if not focus:
                raise LookupError("case not found in this selection")
            index = sql(
                "SELECT COUNT(*)" + where + " AND ordinal<?", (*args, focus[0])
            ).fetchone()[0]
            offset = index // limit * limit
        if offset >= count:
            offset = max(0, count - 1) // limit * limit
        items = sql(
            "SELECT case_id,passed,model_error,judge_error"
            + where
            + " ORDER BY ordinal LIMIT ? OFFSET ?",
            (*args, limit, offset),
        ).fetchall()
        trace = None
        if items:
            selected = case_id or items[0][0]
            body = sql(
                "SELECT result FROM eval_results WHERE run_id=? AND case_id=?",
                (run_id, selected),
            ).fetchone()[0]
            trace = trace_details(Result.model_validate_json(body))
        return {
            "offset": offset,
            "limit": limit,
            "matched": count,
            "items": [
                {"id": key, "passed": bool(passed), "error": bool(model or judge)}
                for key, passed, model, judge in items
            ],
            "trace": trace,
        }
