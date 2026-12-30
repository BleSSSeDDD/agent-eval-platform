import json
import os
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Query, Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from . import (
    analytics,
    assignments,
    evaluators,
    experiments,
    jobs,
    judge_history,
    quality,
    review,
    traces,
    workspace,
)
from .blind import ReviewInstructions, review_pack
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
from .numbers import checked_json
from .runner import runners
from .store import ROOT, Store


@asynccontextmanager
async def lifespan(app: FastAPI):
    workspace.check_private_paths()
    app.state.store = Store()
    app.state.workspace = workspace.Workspace(app.state.store)
    app.state.reviewer_endpoints = frozenset(
        (config, assignments.listing, assignments.queue, assignments.vote)
    )
    app.state.jobs = jobs.Engine()
    try:
        yield
    finally:
        jobs.shutdown(app.state.jobs)


async def validate_numbers(request: Request):
    if any(
        "\x00" in v
        for v in (*request.path_params.values(), *request.query_params.values())
    ):
        raise ValueError("Unsupported null character in URL")
    if request.method in {"POST", "PUT", "PATCH"}:
        data = await request.body()
        if data:
            checked_json(data)


app = FastAPI(
    title="Agent Eval",
    lifespan=lifespan,
    dependencies=[
        Depends(workspace.authorize, scope="function"),
        Depends(validate_numbers),
    ],
)
app.middleware("http")(workspace.browser_guard)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])


@app.exception_handler(RequestValidationError)
async def invalid_request(request: Request, exc: RequestValidationError):
    # Validation errors normally include their input, which can contain tokens.
    if request.scope.get("endpoint") is workspace.login:
        return JSONResponse(
            {"detail": "Expected a username and token."}, status_code=422
        )
    return await request_validation_exception_handler(request, exc)


@app.exception_handler(LookupError)
async def missing(request: Request, exc: LookupError):
    return JSONResponse({"detail": str(exc)}, status_code=404)


@app.exception_handler(ValueError)
async def invalid(request: Request, exc: ValueError):
    return JSONResponse({"detail": str(exc)}, status_code=422)


@app.get("/api/config")
def config(request: Request):
    if request.state.role == "reviewer":
        return {
            "user": request.state.user,
            "role": request.state.role,
            "project": request.state.project,
        }
    error = None
    try:
        available = runners()
    except ValueError:
        available = {}
        error = "Runner configuration is invalid. Check EVAL_RUNNERS_FILE."
    return {
        "user": request.state.user,
        "role": request.state.role,
        "project": request.state.project,
        "runners": [
            {"name": k, "kind": r.kind, "version": r.version}
            for k, r in available.items()
        ],
        "runner_error": error,
        "judge_model": os.getenv("OLLAMA_MODEL") or None,
        "langfuse": all(
            os.getenv("LANGFUSE_" + key)
            for key in ("BASE_URL", "PUBLIC_KEY", "SECRET_KEY")
        ),
    }


def _store(request: Request):
    return getattr(request.state, "store", request.app.state.store)


@app.get("/api/datasets")
def datasets(request: Request):
    return _store(request).datasets()


@app.post("/api/datasets", status_code=201)
def add_dataset(request: Request, payload: DatasetInput):
    return _store(request).add_dataset(payload)


@app.get("/api/datasets/{key}")
def dataset(request: Request, key: Key) -> Dataset:
    return _store(request).dataset(key)


@app.get("/api/datasets/{key}/export")
def export_dataset(request: Request, key: Key):
    data = dataset(request, key)
    return Response(
        content=json.dumps(
            data.model_dump(mode="json")["cases"], ensure_ascii=False, indent=2
        ),
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="cases-{key}.json"'},
    )


@app.get("/api/runs")
def runs(request: Request) -> list[Summary]:
    return _store(request).runs()


@app.post("/api/runs", status_code=201)
def run(request: Request, payload: RunInput) -> Report:
    store = _store(request)
    data = store.dataset(payload.dataset_id)
    baseline = store.report(payload.baseline_id) if payload.baseline_id else None
    enabled = validate_export()
    report = evaluate(
        data,
        payload,
        baseline,
        Ollama() if payload.judge else None,
        evaluator=evaluators.resolve(store, payload.evaluator_id),
    )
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
def get_run(request: Request, key: Key) -> Report:
    return _store(request).report(key)


@app.get("/api/runs/{key}/export")
def export(request: Request, key: Key):
    report = get_run(request, key)
    return Response(
        content=report.model_dump_json(indent=2),
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="run-{key}.json"'},
    )


@app.post("/api/runs/{key}/blind-review")
def blind_review(request: Request, key: Key, instructions: ReviewInstructions):
    return Response(
        content=review_pack(get_run(request, key), instructions.guidance),
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="blind-review-{key}.zip"',
            "Cache-Control": "no-store",
        },
    )


@app.get("/api/runs/{key}/compare/{baseline_id}")
def diff(request: Request, key: Key, baseline_id: Key) -> Comparison:
    current = get_run(request, key)
    return compare(
        current.results,
        current.judge_model,
        get_run(request, baseline_id),
        evaluator_id=current.evaluator_id,
    )


@app.put("/api/runs/{key}/labels/{case_id}")
def label(request: Request, key: Key, case_id: Key, payload: Label) -> Report:
    return _store(request).label(key, case_id, payload.human_ok)


@app.post("/api/runs/{key}/export-traces")
def retry_export(request: Request, key: Key):
    report = get_run(request, key)
    if not validate_export():
        raise ValueError("Configure Langfuse before exporting")
    if report.export_status == "sent":
        raise ValueError("Already exported")
    updated = try_export(report)
    _store(request).update_export(updated)
    return {
        "export_status": updated.export_status,
        "export_error": updated.export_error,
    }


@app.get("/api/runs/{key}/page")
def paged_results(
    request: Request,
    key: Key,
    offset: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
    filter: str = "All",
    q: str = Query("", max_length=100),
    baseline_id: str | None = None,
    focus: Key | None = None,
    compact: bool = False,
):
    return _store(request).page(
        key,
        offset=offset,
        limit=limit,
        filter=filter,
        q=q,
        baseline_id=baseline_id,
        focus=focus,
        compact=compact,
    )


@app.patch("/api/runs/{key}/labels/{case_id}")
def patch_label(request: Request, key: Key, case_id: Key, payload: Label):
    return _store(request).patch_label(key, case_id, payload.human_ok)


app.include_router(workspace.router)
app.include_router(jobs.router)
app.include_router(quality.router)
app.include_router(review.router)
app.include_router(assignments.router)
app.include_router(judge_history.router)
app.include_router(traces.router)
app.include_router(analytics.router)
app.include_router(experiments.router)
app.include_router(evaluators.router)


if (ROOT / "web").is_dir():
    app.mount("/", StaticFiles(directory=ROOT / "web", html=True), name="web")
