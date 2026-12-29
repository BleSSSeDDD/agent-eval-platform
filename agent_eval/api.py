import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from .core import compare, evaluate
from .integrations import Ollama, export_traces
from .models import (
    Comparison,
    Dataset,
    DatasetInput,
    Key,
    Label,
    Report,
    RunInput,
    Summary,
)
from .store import ROOT, Store


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.store = Store()
    yield


app = FastAPI(title="Agent Eval", lifespan=lifespan)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])


@app.exception_handler(LookupError)
async def missing(request: Request, exc: LookupError):
    return JSONResponse({"detail": str(exc)}, status_code=404)


@app.exception_handler(ValueError)
async def invalid(request: Request, exc: ValueError):
    return JSONResponse({"detail": str(exc)}, status_code=422)


@app.get("/api/config")
def config():
    return {
        "judge_model": os.getenv("OLLAMA_MODEL") or None,
        "langfuse": bool(os.getenv("LANGFUSE_BASE_URL")),
    }


@app.get("/api/datasets")
def datasets():
    return app.state.store.datasets()


@app.post("/api/datasets", status_code=201)
def add_dataset(payload: DatasetInput):
    return app.state.store.add_dataset(payload)


@app.get("/api/datasets/{key}")
def dataset(key: Key) -> Dataset:
    return app.state.store.dataset(key)


@app.get("/api/runs")
def runs() -> list[Summary]:
    return app.state.store.runs()


@app.post("/api/runs", status_code=201)
def run(payload: RunInput) -> Report:
    store = app.state.store
    data = store.dataset(payload.dataset_id)
    baseline = store.report(payload.baseline_id) if payload.baseline_id else None
    report = evaluate(data, payload, baseline, Ollama() if payload.judge else None)
    export_traces(report)
    store.save(report)
    return report


@app.get("/api/runs/{key}")
def get_run(key: Key) -> Report:
    return app.state.store.report(key)


@app.get("/api/runs/{key}/export")
def export(key: Key):
    report = get_run(key)
    return Response(
        content=report.model_dump_json(indent=2),
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="run-{key}.json"'},
    )


@app.get("/api/runs/{key}/compare/{baseline_id}")
def diff(key: Key, baseline_id: Key) -> Comparison:
    current = get_run(key)
    return compare(current.results, current.judge_model, get_run(baseline_id))


@app.put("/api/runs/{key}/labels/{case_id}")
def label(key: Key, case_id: Key, payload: Label) -> Report:
    return app.state.store.label(key, case_id, payload.human_ok)


if (ROOT / "web").is_dir():
    app.mount("/", StaticFiles(directory=ROOT / "web", html=True), name="web")
