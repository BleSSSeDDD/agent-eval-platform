"""In-process evaluation for trusted Python agents."""

import asyncio
import inspect
from collections.abc import Callable
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import dataclass, field
from functools import wraps
from threading import Lock
from time import perf_counter

from .core import evaluate
from .models import Call, Case, DatasetInput, Prediction, Report, RunInput
from .numbers import checked_json
from .runner import Runner
from .store import Store, builtins, identify


@dataclass
class _Trace:
    calls: list[Call] = field(default_factory=list)
    times: list[float | None] = field(default_factory=list)
    usage: dict = field(default_factory=dict)
    lock: Lock = field(default_factory=Lock)

    def append(self, call: Call, latency_ms: float | None = None) -> int:
        # Parallel graph branches may share this context across worker threads.
        checked_json(call.model_dump_json().encode())
        with self.lock:
            self.calls.append(call)
            self.times.append(latency_ms)
            return len(self.calls) - 1


_active: ContextVar[_Trace | None] = ContextVar("agent_eval_trace", default=None)


def record_call(name: str, arguments: dict, *, latency_ms: float | None = None) -> None:
    """Record an external tool call from a callback, once per invocation."""
    trace = _active.get()
    if trace is not None:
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
            for key in ("input_tokens", "output_tokens", "cost_usd"):
                value = getattr(metrics, key)
                if value is not None:
                    total = trace.usage.get(key, 0) + value
                    Prediction(id="usage", output=None, **{key: total})
                    trace.usage[key] = total


def tool(function=None, *, name: str | None = None):
    """Decorate a sync or async tool. Capture arguments before the tool can mutate them."""
    if function is None:
        return lambda fn: tool(fn, name=name)
    signature = inspect.signature(function)

    @contextmanager
    def measure(args, kwargs):
        trace = _active.get()
        if trace is None:
            yield
            return
        arguments = signature.bind(*args, **kwargs).arguments
        for key, parameter in signature.parameters.items():
            if parameter.kind == parameter.VAR_KEYWORD:
                arguments.update(arguments.pop(key, {}))
            elif parameter.kind == parameter.VAR_POSITIONAL and key in arguments:
                arguments[key] = list(arguments[key])
            elif key in ("self", "cls"):
                arguments.pop(key, None)
        index = trace.append(Call(name=name or function.__name__, arguments=arguments))
        started = perf_counter()
        try:
            yield
        finally:
            trace.times[index] = (perf_counter() - started) * 1000

    @wraps(function)
    def sync_tool(*args, **kwargs):
        with measure(args, kwargs):
            return function(*args, **kwargs)

    @wraps(function)
    async def async_tool(*args, **kwargs):
        with measure(args, kwargs):
            return await function(*args, **kwargs)

    return async_tool if inspect.iscoroutinefunction(function) else sync_tool


def python_runner(agent: Callable, version: str) -> Runner:
    if not callable(agent):
        agent = getattr(agent, "ainvoke", None) or getattr(agent, "invoke", None)
    if not callable(agent):
        raise ValueError("provide a callable agent or a compiled graph")  # noqa: TRY004

    async def invoke(case: Case) -> Prediction:
        trace = _Trace()
        token = _active.set(trace)
        try:
            value = deepcopy(case.input)
            if inspect.iscoroutinefunction(agent):
                result = agent(value)
            else:
                result = await asyncio.to_thread(agent, value)
            if inspect.isawaitable(result):
                result = await result
            prediction = Prediction(
                id=case.id,
                output=result,
                calls=trace.calls,
                call_latencies_ms=trace.times,
                **trace.usage,
            )
            checked_json(prediction.model_dump_json().encode())
            return prediction
        except Exception as exc:  # noqa: BLE001 - retain completed calls on agent failure
            return Prediction(
                id=case.id,
                error="Agent timed out"
                if isinstance(exc, TimeoutError)
                else "Agent failed",
                calls=trace.calls,
                call_latencies_ms=trace.times,
                **trace.usage,
            )
        finally:
            _active.reset(token)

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
