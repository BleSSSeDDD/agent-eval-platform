import json
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, Query, Request
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from .core import compare, evaluate
from .integrations import Ollama, try_export, validate_export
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
        "langfuse": all(
            os.getenv("LANGFUSE_" + key)
            for key in ("BASE_URL", "PUBLIC_KEY", "SECRET_KEY")
        ),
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


@app.get("/api/datasets/{key}/export")
def export_dataset(key: Key):
    data = dataset(key)
    return Response(
        content=json.dumps(
            data.model_dump(mode="json")["cases"], ensure_ascii=False, indent=2
        ),
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="cases-{key}.json"'},
    )


@app.get("/api/runs")
def runs() -> list[Summary]:
    return app.state.store.runs()


@app.post("/api/runs", status_code=201)
def run(payload: RunInput) -> Report:
    store = app.state.store
    data = store.dataset(payload.dataset_id)
    baseline = store.report(payload.baseline_id) if payload.baseline_id else None
    enabled = validate_export()
    report = evaluate(data, payload, baseline, Ollama() if payload.judge else None)
    return persist(store, report, enabled)


def persist(store, report, enabled):
    if enabled:
        report.export_status = "pending"
    store.save(report)
    if enabled:
        report = try_export(report)
        store.update_export(report)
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


@app.post("/api/runs/{key}/export-traces")
def retry_export(key: Key):
    report = get_run(key)
    if not validate_export():
        raise ValueError("Configure Langfuse before exporting")
    if report.export_status == "sent":
        raise ValueError("Already exported")
    updated = try_export(report)
    app.state.store.update_export(updated)
    return {
        "export_status": updated.export_status,
        "export_error": updated.export_error,
    }


@app.get("/api/runs/{key}/page")
def paged_results(
    key: Key,
    offset: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
    filter: str = "All",
    q: str = Query("", max_length=100),
    baseline_id: str | None = None,
    focus: Key | None = None,
):
    return app.state.store.page(
        key,
        offset=offset,
        limit=limit,
        filter=filter,
        q=q,
        baseline_id=baseline_id,
        focus=focus,
    )


@app.patch("/api/runs/{key}/labels/{case_id}")
def patch_label(key: Key, case_id: Key, payload: Label):
    return app.state.store.patch_label(key, case_id, payload.human_ok)


if (ROOT / "web").is_dir():
    app.mount("/", StaticFiles(directory=ROOT / "web", html=True), name="web")
