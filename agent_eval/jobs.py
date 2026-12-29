"""Single-process queue. Only explicit submissions and resumes start agent calls."""

import logging
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass
from threading import Event, Lock
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Query, Request

from . import evaluators, runner
from . import job_store as db
from .core import assemble_report, case_fingerprint, check
from .integrations import Ollama, try_export, validate_export
from .job_store import JobInput, Spec
from .models import Dataset, Key, Report, Result, RunInput
from .store import Store

router = APIRouter(prefix="/api/jobs", tags=["Jobs"])
log = logging.getLogger(__name__)


@dataclass
class Plan:
    store: Store
    spec: Spec
    agent: runner.Runner
    dataset: Dataset
    baseline: Report | None
    judge: Ollama | None
    evaluator: evaluators.Evaluator | None
    export: bool


def prepare(store, payload, previous=None, *, retry=False):
    data = store.dataset(payload.dataset_id)
    baseline = store.report(payload.baseline_id) if payload.baseline_id else None
    agent = runner.resolve(payload.runner)
    judge = Ollama() if payload.judge else None
    evaluator = evaluators.resolve(store, payload.evaluator_id)
    agent.preflight(data, baseline, judge, evaluator=evaluator)
    spec = Spec(
        **payload.model_dump(exclude={"version"}),
        version=payload.version or agent.version,
        runner_version=agent.version,
        runner_hash=agent.config_hash,
        judge_model=evaluator.model if evaluator else judge.model if judge else None,
        evaluator_name=evaluator.name if evaluator else None,
        evaluator_version=evaluator.version if evaluator else None,
        total=len(data.cases),
        dataset_hash=case_fingerprint(data.cases),
        retry_of=previous["id"] if retry else previous and previous["retry_of"],
    )
    if previous and any(
        previous[k] != getattr(spec, k)
        for k in ("runner_version", "runner_hash", "judge_model", "dataset_hash")
    ):
        raise HTTPException(
            409, "Dataset, runner version or judge changed. Start a new job."
        )
    return Plan(store, spec, agent, data, baseline, judge, evaluator, validate_export())


def _case(plan, key, case, prediction, stop):
    if stop.is_set():
        return
    if prediction is None:
        prediction = plan.agent.predict(case.model_copy(deep=True))
        if prediction.id != case.id:
            raise ValueError("Prediction ID differs from case ID")
        if (plan.judge or plan.evaluator) and not prediction.error:
            db.save_prediction(plan.store, key, prediction)
    if (plan.judge or plan.evaluator) and not prediction.error and stop.is_set():
        return
    result = check(case, prediction, plan.judge, evaluator=plan.evaluator)
    db.save_result(plan.store, key, result)
    return result


def _cases(plan, key, stop):
    saved = db.checkpoints(plan.store, key)
    pending = iter(
        c for c in plan.dataset.cases if not isinstance(saved.get(c.id), Result)
    )
    # Bound even the number of submitted futures. Cancellation drains only
    # already-started calls, without scheduling the remainder of the dataset.
    with ThreadPoolExecutor(plan.spec.concurrency) as pool:
        active = set()
        while True:
            while not stop.is_set() and len(active) < plan.spec.concurrency:
                case = next(pending, None)
                if case is None:
                    break
                active.add(
                    pool.submit(_case, plan, key, case, saved.get(case.id), stop)
                )
            if not active:
                break
            done, active = wait(active, return_when=FIRST_COMPLETED)
            for future in done:
                result = future.result()
                if result:
                    saved[result.case.id] = result
    if not stop.is_set():
        return [saved[c.id] for c in plan.dataset.cases]


def _persist(plan, key, results):
    spec = plan.spec
    request = RunInput(
        dataset_id=spec.dataset_id,
        version=spec.version,
        judge=spec.judge,
        evaluator_id=spec.evaluator_id,
        min_pass=spec.min_pass,
        baseline_id=spec.baseline_id,
    )
    report = assemble_report(
        plan.dataset,
        request,
        plan.baseline,
        spec.judge_model,
        results,
        evaluator=plan.evaluator,
    )
    report.id = key
    if plan.export:
        report.export_status = "pending"
    plan.store.save(report)
    if plan.export:
        plan.store.update_export(try_export(report))


class Engine:
    """One FIFO coordinator per application, with bounded parallelism within a job."""

    def __init__(self):
        self.queue = ThreadPoolExecutor(1, thread_name_prefix="eval-job")
        self.lock = Lock()
        self.stops: dict[str, Event] = {}
        self.pending: dict[Event, Plan] = {}
        self.closing = False

    def _schedule(self, key, plan):
        # A cancelled future can remain in the executor queue behind a slow
        # model call. Retain the dataset only until the job starts or cancels.
        stop = self.stops[key] = Event()
        self.pending[stop] = plan
        self.queue.submit(self._start, key, stop)

    def _start(self, key, stop):
        with self.lock:
            plan = self.pending.pop(stop, None)
        if plan is not None:
            self._run(plan, key, stop)

    def enqueue(self, plan, resume=None):
        with self.lock:
            if self.closing:
                raise HTTPException(503, "Job queue is shutting down")
            if len(self.stops) >= 32:
                raise HTTPException(429, "Job queue is full. Try again later.")
            if resume:
                key = resume["id"]
                db.transition(plan.store, key, resume["status"], "queued")
            else:
                key = uuid4().hex
                db.insert(plan.store, key, plan.spec)
            self._schedule(key, plan)
            return db.get(plan.store, key)

    def enqueue_many(self, plan, count, on_insert=None):
        """Reserve all repeats together with their experiment links, before execution."""
        if not 1 <= count <= 10:
            raise ValueError("Expected 1 to 10 repetitions")
        with self.lock:
            if self.closing:
                raise HTTPException(503, "Job queue is shutting down")
            if len(self.stops) + count > 32:
                raise HTTPException(
                    429, "Not enough queue capacity for all repetitions"
                )
            keys = [uuid4().hex for _ in range(count)]
            with plan.store.session() as sql:
                for key in keys:
                    db.insert_sql(sql, key, plan.spec)
                if on_insert is not None:
                    on_insert(sql, keys)
            for key in keys:
                self._schedule(key, plan)
            return [db.get(plan.store, key) for key in keys]

    def cancel(self, store, key):
        with self.lock:
            status = db.get(store, key)["status"]
            if status not in ("queued", "running") or key not in self.stops:
                raise HTTPException(409, "Only queued or running jobs can be cancelled")
            target = "cancelled" if status == "queued" else "cancelling"
            db.transition(store, key, status, target)
            self.stops[key].set()
            if status == "queued":
                self.pending.pop(self.stops[key], None)
                del self.stops[key]
            return db.get(store, key)

    def _run(self, plan, key, stop):
        store = plan.store
        try:
            with self.lock:
                # A cancelled queued job can already have been resumed.
                if self.stops.get(key) is not stop:
                    return
                if self.closing:
                    db.transition(store, key, "queued", "interrupted")
                    return
                db.transition(store, key, "queued", "running")
            results = _cases(plan, key, stop)
            with self.lock:
                if stop.is_set():
                    current = db.get(store, key)["status"]
                    target = "cancelled" if current == "cancelling" else "interrupted"
                    db.transition(store, key, current, target)
                    return
                db.transition(store, key, "running", "finishing")
            _persist(plan, key, results)
            db.transition(store, key, "finishing", "completed")
        except Exception as exc:  # noqa: BLE001 - never expose provider data in errors
            log.error("Job %s stopped (%s)", key, type(exc).__name__)
            with self.lock:
                current = db.get(store, key)["status"]
                with store.session() as sql:
                    saved = sql("SELECT 1 FROM eval_runs WHERE id=?", (key,)).fetchone()
                if saved:
                    db.transition(
                        store, key, current, "completed", "Check trace export in Runs."
                    )
                else:
                    db.transition(
                        store,
                        key,
                        current,
                        "failed",
                        "Processing stopped. Check server logs and resume from saved cases.",
                    )
        finally:
            with self.lock:
                if self.stops.get(key) is stop:
                    del self.stops[key]


def init(store):
    db.init(store)
    return Engine()


def shutdown(engine):
    with engine.lock:
        engine.closing = True
        for stop in engine.stops.values():
            stop.set()
    engine.queue.shutdown(wait=True)


def submit(store, engine, payload: JobInput):
    return engine.enqueue(prepare(store, payload))


def _store(request):
    return getattr(request.state, "store", request.app.state.store)


@router.post("", status_code=202)
def create(request: Request, payload: JobInput):
    return submit(_store(request), request.app.state.jobs, payload)


@router.get("")
def jobs(
    request: Request, offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=200)
):
    return db.recent(_store(request), offset, limit)


@router.get("/{key}")
def job(request: Request, key: Key):
    return db.get(_store(request), key)


@router.post("/{key}/cancel", status_code=202)
def cancel(request: Request, key: Key):
    return request.app.state.jobs.cancel(_store(request), key)


def _restart(request, key, *, retry):
    from .experiments import original_data, record_retry

    store = _store(request)
    previous = db.get(store, key)
    if retry:
        if previous["status"] != "completed" or not previous["errors"]:
            raise HTTPException(
                409, "Retry requires a completed job with agent or judge errors"
            )
    elif previous["status"] not in ("cancelled", "interrupted", "failed"):
        raise HTTPException(409, "Only stopped or interrupted jobs can be resumed")
    payload = JobInput(**{k: previous[k] for k in JobInput.model_fields})
    plan = prepare(store, payload, previous, retry=retry)
    plan.dataset = original_data(store, key) or plan.dataset
    engine = request.app.state.jobs
    if retry:
        return engine.enqueue_many(
            plan, 1, lambda sql, ids: record_retry(sql, key, ids)
        )[0]
    return engine.enqueue(plan, resume=previous)


@router.post("/{key}/resume", status_code=202)
def resume(request: Request, key: Key):
    return _restart(request, key, retry=False)


@router.post("/{key}/retry", status_code=202)
def retry(request: Request, key: Key):
    return _restart(request, key, retry=True)
