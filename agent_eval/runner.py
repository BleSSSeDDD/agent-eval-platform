"""Case runners. Only the server owner's registry is visible to the web API."""

import asyncio
import os
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from functools import cache, partial
from hashlib import sha256
from pathlib import Path
from time import perf_counter
from typing import Literal

import httpx
from pydantic import Field, TypeAdapter

from .core import preflight
from .models import Case, Dataset, Key, Model, Name, Prediction, Report
from .numbers import checked_json

MAX_RESPONSE = 2 * 1024 * 1024


@dataclass(frozen=True)
class Runner:
    version: str
    kind: Literal["demo", "http", "python"]
    _invoke: Callable[[Case], Awaitable[Prediction]] = field(repr=False)
    config_hash: str | None = None

    async def apredict(self, case: Case) -> Prediction:
        start = perf_counter()
        try:
            result = await self._invoke(case)
        except (TimeoutError, httpx.TimeoutException):
            result = Prediction(id=case.id, error="Agent timed out")
        except httpx.HTTPStatusError as exc:
            result = Prediction(
                id=case.id, error=f"Agent returned HTTP {exc.response.status_code}"
            )
        except httpx.HTTPError:
            result = Prediction(id=case.id, error="Agent connection failed")
        except Exception:  # noqa: BLE001 - isolate each agent's runtime failures
            # Exceptions can contain headers, inputs, and provider credentials.
            result = Prediction(id=case.id, error="Agent failed")
        result.latency_ms = (perf_counter() - start) * 1000
        if result.spans and any(s.end_ms > result.latency_ms + 1 for s in result.spans):
            return Prediction(
                id=case.id, error="Invalid agent timing", latency_ms=result.latency_ms
            )
        return result

    def predict(self, case: Case) -> Prediction:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(self.apredict(case))
        raise RuntimeError("use await runner.apredict() inside an event loop")

    def preflight(
        self,
        dataset: Dataset,
        baseline: Report | None = None,
        judge=None,
        *,
        evaluator=None,
    ) -> None:
        if self.kind == "demo" and dataset.id != "demo":
            raise ValueError("demo runners require the demo dataset")
        preflight(dataset, baseline, judge, evaluator)

    async def batch(
        self, dataset: Dataset, baseline: Report | None = None, judge=None
    ) -> list[Prediction]:
        self.preflight(dataset, baseline, judge)
        return [await self.apredict(case) for case in dataset.cases]


class _Endpoint(Model):
    version: Name
    url: str
    timeout_s: float = Field(default=30, gt=0, le=300)
    token_env: str | None = Field(default=None, pattern=r"^[a-zA-Z_][a-zA-Z0-9_]*$")


@cache
def _trust_store():
    # Reading the platform trust store per case distorts both timeouts and p95.
    return httpx.create_ssl_context(trust_env=False)


async def _http(case: Case, *, endpoint: _Endpoint) -> Prediction:
    headers = {"Accept-Encoding": "identity"}
    token = None
    if endpoint.token_env:
        token = os.getenv(endpoint.token_env)
        if not token:
            return Prediction(id=case.id, error="Agent token unavailable")
        headers["Authorization"] = f"Bearer {token}"

    # Bound total runtime as well as each network operation. Never follow redirects
    # or forward credentials to a proxy inherited from the host environment.
    async with (
        asyncio.timeout(endpoint.timeout_s),
        httpx.AsyncClient(
            timeout=endpoint.timeout_s,
            verify=_trust_store(),
            trust_env=False,
            follow_redirects=False,
        ) as client,
        client.stream(
            "POST",
            endpoint.url,
            json={"id": case.id, "input": case.input},
            headers=headers,
        ) as response,
    ):
        response.raise_for_status()
        if response.headers.get("Content-Encoding", "identity").lower() != "identity":
            return Prediction(id=case.id, error="Unsupported agent response encoding")
        body = bytearray()
        async for chunk in response.aiter_bytes():
            if len(body) + len(chunk) > MAX_RESPONSE:
                return Prediction(id=case.id, error="Agent response too large")
            body.extend(chunk)
    try:
        payload = _response.validate_json(checked_json(body))
        payload.setdefault("id", case.id)
        result = Prediction.model_validate(payload)
        if result.id != case.id or (token and token in result.model_dump_json()):
            raise ValueError
    except ValueError:
        return Prediction(id=case.id, error="Invalid agent response")
    if result.error:
        return Prediction(id=case.id, error="Agent reported failure")
    return result


_response = TypeAdapter(dict[str, object])
_registry = TypeAdapter(dict[Key, _Endpoint])


async def _demo(case: Case, *, version: str) -> Prediction:
    from .demo import predict

    return await asyncio.to_thread(predict, case, version)


def runners() -> dict[str, Runner]:
    available = {
        f"demo-{v}": Runner(v, "demo", partial(_demo, version=v)) for v in ("v1", "v2")
    }
    filename = os.getenv("EVAL_RUNNERS_FILE")
    if not filename:
        return available
    try:
        endpoints = _registry.validate_json(
            Path(filename).read_text(encoding="utf-8-sig")
        )
        for key, endpoint in endpoints.items():
            url = httpx.URL(endpoint.url)
            if (
                key in available
                or url.scheme not in {"http", "https"}
                or not url.host
                or url.userinfo
                or url.query
                or url.fragment
            ):
                raise ValueError
            _trust_store()
            available[key] = Runner(
                endpoint.version,
                "http",
                partial(_http, endpoint=endpoint),
                sha256(endpoint.model_dump_json().encode()).hexdigest(),
            )
    except (OSError, ValueError, httpx.InvalidURL):
        raise ValueError("Invalid EVAL_RUNNERS_FILE configuration") from None
    return available


def resolve(name: str) -> Runner:
    try:
        return runners()[name]
    except KeyError:
        raise ValueError("Unknown agent runner") from None
