"""In-process evaluation for trusted Python agents."""

import asyncio
import inspect
import json
from collections.abc import Callable
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import dataclass, field
from functools import wraps
from threading import Lock
from time import perf_counter

from pydantic import JsonValue, TypeAdapter

from .core import evaluate
from .models import (
    Call,
    Case,
    DatasetInput,
    Milliseconds,
    Prediction,
    Report,
    RunInput,
    Span,
)
from .numbers import checked_json
from .runner import Runner
from .store import Store, builtins, identify


@dataclass
class _Trace:
    origin: float = field(default_factory=perf_counter)
    calls: list[Call] = field(default_factory=list)
    times: list[float | None] = field(default_factory=list)
    usage: dict = field(default_factory=dict)
    closed: dict[str, Span] = field(default_factory=dict)
    counter: int = 0
    lock: Lock = field(default_factory=Lock)

    def append(self, call: Call, latency_ms: float | None = None):
        checked_json(call.model_dump_json().encode())
        self.calls.append(call)
        self.times.append(latency_ms)

    def prediction(self, **values):
        # A detached task may still be running. Never fabricate its finish time
        # or claim containment when a child outlived its enclosing span.
        with self.lock:
            spans = []
            for key in sorted(self.closed, key=int):
                item = self.closed[key]
                if item.parent_id is not None:
                    parent = self.closed.get(item.parent_id)
                    if parent is None or parent.end_ms < item.end_ms:
                        item = item.model_copy(update={"parent_id": None})
                spans.append(item)
            return Prediction(
                calls=self.calls,
                call_latencies_ms=self.times,
                spans=spans,
                **self.usage,
                **values,
            )


_active: ContextVar[_Trace | None] = ContextVar("agent_eval_trace", default=None)
_stack: ContextVar[tuple[Span, ...]] = ContextVar("agent_eval_stack", default=())
_absent = object()
_json = TypeAdapter(JsonValue)
_latency = TypeAdapter(Milliseconds)


def _payload(value):
    data = _json.validate_python(value, strict=True)
    checked_json(json.dumps(data, allow_nan=False, ensure_ascii=False).encode())
    return data


class _Capture:
    def __init__(self, item: Span | None):
        self._item = item

    def set_output(self, value):
        """Store an explicitly selected JSON result. Omit unsupported values."""
        if self._item is not None:
            try:
                self._item.output = _payload(value)
            except (TypeError, ValueError, RecursionError, OverflowError):
                # Instrumentation must not break tools returning Python objects.
                pass


@contextmanager
def _measure(name, kind, *, model=None, input=_absent, call=None):
    trace = _active.get()
    if trace is None:
        yield _Capture(None)
        return
    stack = _stack.get()
    payload = {} if input is _absent else {"input": _payload(input)}
    with trace.lock:
        trace.counter += 1
        start = (perf_counter() - trace.origin) * 1000
        item = Span(
            id=str(trace.counter),
            parent_id=stack[-1].id if stack else None,
            name=name,
            kind=kind,
            model=model,
            start_ms=start,
            end_ms=start,
            call_index=len(trace.calls) if call else None,
            **payload,
        )
        if call:
            trace.append(call)
    token = _stack.set((*stack, item))
    capture = _Capture(item)
    try:
        yield capture
    except BaseException as exc:
        # Provider exception text can include credentials or private inputs.
        item.error = "failed"
        if isinstance(exc, TimeoutError):
            item.error = "timeout"
        if isinstance(exc, asyncio.CancelledError):
            item.error = "cancelled"
        raise
    finally:
        item.end_ms = (perf_counter() - trace.origin) * 1000
        _stack.reset(token)
        capture._item = None
        with trace.lock:
            trace.closed[item.id] = item
            if item.call_index is not None:
                trace.times[item.call_index] = item.end_ms - item.start_ms


def span(name: str, *, kind="step", model: str | None = None, input=_absent):
    """Measure a block with 'with sdk.span(...) as step'.

    For a model request set kind="llm", pass the model name and call
    record_usage inside the block. Only pass input= or call step.set_output()
    with values safe to store and export.
    """
    return _measure(name, kind, model=model, input=input)


@contextmanager
def _recording(name="Agent"):
    trace = _Trace()
    token = _active.set(trace)
    stack = _stack.set(())
    try:
        with span(name, kind="agent"):
            yield trace
    finally:
        _stack.reset(stack)
        _active.reset(token)


def record_call(name: str, arguments: dict, *, latency_ms: float | None = None) -> None:
    """Record an external tool call from a callback, once per invocation."""
    trace = _active.get()
    if trace is not None:
        if latency_ms is not None:
            latency_ms = _latency.validate_python(latency_ms, strict=True)
        with trace.lock:
            trace.append(Call(name=name, arguments=arguments), latency_ms)


def record_usage(*, input_tokens=None, output_tokens=None, cost_usd=None) -> None:
    """Add measured usage from one model request to the active prediction."""
    trace = _active.get()
    if trace is not None:
        metrics = Prediction(
            id="usage",
            output=None,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cost_usd=cost_usd,
        )
        with trace.lock:
            llm = next(
                (
                    s
                    for s in reversed(_stack.get())
                    if s.kind == "llm" and s.id not in trace.closed
                ),
                None,
            )
            for key in ("input_tokens", "output_tokens", "cost_usd"):
                value = getattr(metrics, key)
                if value is not None:
                    total = trace.usage.get(key, 0) + value
                    Prediction(id="usage", output=None, **{key: total})
                    trace.usage[key] = total
                    if llm is not None:
                        setattr(llm, key, (getattr(llm, key) or 0) + value)


def tool(function=None, *, name: str | None = None, capture_output: bool = False):
    """Trace arguments and duration. Opt in only for JSON outputs safe to store."""
    if function is None:
        return lambda fn: tool(fn, name=name, capture_output=capture_output)
    signature = inspect.signature(function)

    def measure(args, kwargs):
        label = name or function.__name__
        if _active.get() is None:
            return _measure(label, "tool")
        arguments = signature.bind(*args, **kwargs).arguments
        for key, parameter in signature.parameters.items():
            if parameter.kind == parameter.VAR_KEYWORD:
                arguments.update(arguments.pop(key, {}))
            elif parameter.kind == parameter.VAR_POSITIONAL and key in arguments:
                arguments[key] = list(arguments[key])
            elif key in ("self", "cls"):
                arguments.pop(key, None)
        return _measure(label, "tool", call=Call(name=label, arguments=arguments))

    @wraps(function)
    def sync_tool(*args, **kwargs):
        with measure(args, kwargs) as step:
            result = function(*args, **kwargs)
            if capture_output:
                step.set_output(result)
            return result

    @wraps(function)
    async def async_tool(*args, **kwargs):
        with measure(args, kwargs) as step:
            result = await function(*args, **kwargs)
            if capture_output:
                step.set_output(result)
            return result

    return async_tool if inspect.iscoroutinefunction(function) else sync_tool


def python_runner(agent: Callable, version: str) -> Runner:
    if not callable(agent):
        agent = getattr(agent, "ainvoke", None) or getattr(agent, "invoke", None)
    if not callable(agent):
        raise ValueError("provide a callable agent or a compiled graph")  # noqa: TRY004

    async def invoke(case: Case) -> Prediction:
        try:
            with _recording() as trace:
                value = deepcopy(case.input)
                if inspect.iscoroutinefunction(agent):
                    result = agent(value)
                else:
                    result = await asyncio.to_thread(agent, value)
                if inspect.isawaitable(result):
                    result = await result
            prediction = trace.prediction(id=case.id, output=result)
            checked_json(prediction.model_dump_json().encode())
            return prediction
        except Exception as exc:  # noqa: BLE001 - retain completed calls on agent failure
            return trace.prediction(
                id=case.id,
                error="Agent timed out"
                if isinstance(exc, TimeoutError)
                else "Agent failed",
            )

    return Runner(version, "python", invoke)


async def arun(
    agent,
    cases: DatasetInput | list[Case | dict],
    *,
    version: str,
    name: str = "Python SDK",
    min_pass: float = 1.0,
    baseline: Report | None = None,
    judge=None,
    save: bool = False,
) -> Report:
    """Evaluate every case, optionally persisting both reports in dashboard history."""
    source = (
        cases
        if isinstance(cases, DatasetInput)
        else DatasetInput(name=name, cases=cases)
    )
    checked_json(source.model_dump_json().encode())
    dataset = identify(source, builtins())
    request = RunInput(
        dataset_id=dataset.id,
        version=version,
        min_pass=min_pass,
        judge=judge is not None,
        baseline_id=baseline.id if baseline else None,
    )
    runner = python_runner(agent, request.version)
    request.predictions = await runner.batch(dataset, baseline, judge)
    report = await asyncio.to_thread(evaluate, dataset, request, baseline, judge)
    if save:

        def persist():
            store = Store()
            store.add_dataset(dataset)
            if baseline:
                store.save(baseline, if_absent=True)
            store.save(report)

        await asyncio.to_thread(persist)
    return report


def run(agent, cases, **options) -> Report:
    """Synchronous wrapper. In a notebook or running event loop use await arun(...)."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(arun(agent, cases, **options))
    raise RuntimeError("use await agent_eval.sdk.arun() inside an event loop")
