"""Immutable experiment revisions and the provenance of runs and re-scores."""

import json
from datetime import UTC, datetime
from hashlib import sha256
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import Field

from . import evaluators, jobs
from .core import case_fingerprint, evaluate
from .job_store import JobInput
from .models import Dataset, Key, Model, Name, Rate, RunInput, Summary

router = APIRouter(prefix="/api/experiments", tags=["Experiments"])


class Draft(Model):
    name: Name
    previous_id: Key | None = None
    dataset_id: Key
    runner: Key
    version: Name | None = None
    evaluator_id: Key | None = None
    min_pass: Rate = 1.0
    concurrency: int = Field(default=2, ge=1, le=8)
    model: Name | None = None
    prompt_revision: Name | None = None
    prompt: str | None = Field(default=None, min_length=1, max_length=32000)

    def job(self):
        # Model and prompt describe the deployment. The registered agent owns
        # its inference settings and receives only its ordinary case input.
        return JobInput(
            dataset_id=self.dataset_id,
            runner=self.runner,
            version=self.version,
            evaluator_id=self.evaluator_id,
            min_pass=self.min_pass,
            concurrency=self.concurrency,
        )


class Snapshot(Draft):
    id: Key
    series_id: Key
    revision: int
    created_at: datetime
    version: Name
    runner_version: Name
    runner_hash: str | None = None
    runner_kind: str
    dataset_hash: str
    dataset_name: Name
    total: int
    requires_evaluator: bool
    prompt_hash: str | None
    evaluator: evaluators.Revision | None


class Launch(Model):
    repetitions: int = Field(default=1, ge=1, le=10)


class Rescore(Model):
    run_id: Key
    evaluator_id: Key | None


def init(store):
    with store.session() as sql:
        # Share identical case snapshots, including across experiment series.
        sql(
            "CREATE TABLE IF NOT EXISTS eval_experiment_data (id TEXT PRIMARY KEY, body TEXT NOT NULL)"
        )
        sql(
            "CREATE TABLE IF NOT EXISTS eval_experiments ("
            "id TEXT PRIMARY KEY, series_id TEXT NOT NULL, revision INTEGER NOT NULL, "
            "name TEXT NOT NULL, name_key TEXT NOT NULL, created_at TEXT NOT NULL, "
            "data_id TEXT NOT NULL REFERENCES eval_experiment_data(id), body TEXT NOT NULL, "
            "UNIQUE(name_key, revision))"
        )
        sql(
            "CREATE TABLE IF NOT EXISTS eval_experiment_batches ("
            "id TEXT PRIMARY KEY, experiment_id TEXT NOT NULL REFERENCES eval_experiments(id), "
            "created_at TEXT NOT NULL, source_run_id TEXT REFERENCES eval_runs(id))"
        )
        sql(
            "CREATE INDEX IF NOT EXISTS eval_experiment_history "
            "ON eval_experiment_batches(experiment_id,created_at,id)"
        )
        # A job reserves its report ID before execution. Re-scores have a
        # report but no job. Both identities survive restarts and cancellation.
        sql(
            "CREATE TABLE IF NOT EXISTS eval_experiment_items ("
            "target_id TEXT PRIMARY KEY, batch_id TEXT NOT NULL REFERENCES eval_experiment_batches(id), "
            "ordinal INTEGER NOT NULL, UNIQUE(batch_id,ordinal))"
        )


def _store(request):
    return getattr(request.state, "store", request.app.state.store)


def _snapshot(store, key):
    with store.session() as sql:
        row = sql("SELECT body FROM eval_experiments WHERE id=?", (key,)).fetchone()
    if not row:
        raise LookupError("Experiment revision not found")
    return Snapshot.model_validate_json(row[0])


def _evaluator(store, key):
    return evaluators.revision(store, key) if key else None


@router.get("")
def revisions(request: Request):
    fields = ("id", "series_id", "revision", "name", "created_at")
    with _store(request).session() as sql:
        rows = sql(
            "SELECT id,series_id,revision,name,created_at FROM eval_experiments "
            "ORDER BY created_at DESC,id DESC"
        ).fetchall()
    return [dict(zip(fields, row, strict=True)) for row in rows]


@router.get("/{key}")
def get(request: Request, key: Key) -> Snapshot:
    return _snapshot(_store(request), key)


@router.post("", status_code=201)
def publish(request: Request, payload: Draft) -> Snapshot:
    store = _store(request)
    previous = _snapshot(store, payload.previous_id) if payload.previous_id else None
    if previous and previous.name != payload.name:
        raise ValueError("Keep the experiment name when saving a new revision")
    plan = jobs.prepare(store, payload.job())
    key = uuid4().hex
    snapshot = Snapshot(
        **payload.model_dump(exclude={"version"}),
        id=key,
        series_id=previous.series_id if previous else key,
        revision=previous.revision + 1 if previous else 1,
        created_at=datetime.now(UTC),
        version=plan.spec.version,
        runner_version=plan.spec.runner_version,
        runner_hash=plan.spec.runner_hash,
        runner_kind=plan.agent.kind,
        dataset_hash=plan.spec.dataset_hash,
        dataset_name=plan.dataset.name,
        total=plan.spec.total,
        requires_evaluator=any(c.match == "judge" for c in plan.dataset.cases),
        prompt_hash=sha256(payload.prompt.encode()).hexdigest()
        if payload.prompt
        else None,
        evaluator=_evaluator(store, payload.evaluator_id),
    )
    data = plan.dataset.model_dump_json()
    data_id = sha256(data.encode()).hexdigest()
    with store.session() as sql:
        sql(
            "INSERT INTO eval_experiment_data(id,body) VALUES (?,?) ON CONFLICT(id) DO NOTHING",
            (data_id, data),
        )
        inserted = sql(
            "INSERT INTO eval_experiments(id,series_id,revision,name,name_key,created_at,data_id,body) "
            "VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(name_key,revision) DO NOTHING",
            (
                key,
                snapshot.series_id,
                snapshot.revision,
                snapshot.name,
                snapshot.name.casefold(),
                snapshot.created_at.isoformat(),
                data_id,
                snapshot.model_dump_json(),
            ),
        )
        if not inserted.rowcount:
            raise HTTPException(
                409,
                "Revision already exists. Open the latest revision or use another name.",
            )
    return snapshot


def _record(sql, experiment_id, batch_id, ids, source=None):
    sql(
        "INSERT INTO eval_experiment_batches(id,experiment_id,created_at,source_run_id) "
        "VALUES (?,?,?,?)",
        (batch_id, experiment_id, datetime.now(UTC).isoformat(), source),
    )
    for ordinal, target in enumerate(ids, 1):
        sql(
            "INSERT INTO eval_experiment_items(target_id,batch_id,ordinal) VALUES (?,?,?)",
            (target, batch_id, ordinal),
        )


def record_retry(sql, source, ids):
    row = sql(
        "SELECT b.experiment_id FROM eval_experiment_items i "
        "JOIN eval_experiment_batches b ON i.batch_id=b.id WHERE i.target_id=?",
        (source,),
    ).fetchone()
    if row:
        _record(sql, row[0], uuid4().hex, ids, source)


def _kind(source, job):
    if source:
        return "retry" if job else "rescore"
    return "run"


def _history(store, snapshot, *, batch_id=None, limit=None, offset=0):
    # Page by batch so a group of repetitions never straddles two pages.
    params = [snapshot.id]
    query = "SELECT * FROM eval_experiment_batches WHERE experiment_id=?"
    if batch_id:
        query += " AND id=?"
        params.append(batch_id)
    if limit:
        query += " ORDER BY created_at DESC,id DESC LIMIT ? OFFSET ?"
        params.extend([limit, offset])
    with store.session() as sql:
        rows = sql(
            "SELECT b.id,b.created_at,b.source_run_id,i.ordinal,j.id,j.status,j.completed,r.summary "
            f"FROM ({query}) b JOIN eval_experiment_items i ON i.batch_id=b.id "
            "LEFT JOIN eval_jobs j ON j.id=i.target_id "
            "LEFT JOIN eval_runs r ON r.id=i.target_id "
            "ORDER BY b.created_at DESC,b.id DESC,i.ordinal",
            tuple(params),
        ).fetchall()
    batches = {}
    for key, stamp, source, ordinal, job, status, done, raw in rows:
        if key not in batches:
            batches[key] = {
                "id": key,
                "experiment_id": snapshot.id,
                "series_id": snapshot.series_id,
                "created_at": stamp,
                "kind": _kind(source, job),
                "source_run_id": source,
                "items": [],
            }
        summary = Summary.model_validate_json(raw) if raw else None
        batches[key]["items"].append(
            {
                "ordinal": ordinal,
                "job_id": job,
                "status": status or "completed",
                "completed": summary.total if summary else done,
                "run_id": summary.id if summary else None,
                "summary": summary.model_dump(mode="json") if summary else None,
            }
        )
    return list(batches.values())


@router.get("/{key}/history")
def history(
    request: Request,
    key: Key,
    offset: int = Query(0, ge=0),
    limit: int = Query(40, ge=1, le=200),
):
    store = _store(request)
    return _history(store, _snapshot(store, key), limit=limit, offset=offset)


def run_links(store, dataset_id=None):
    """Provenance of saved reports for analytics, excluding unfinished jobs."""
    with store.session() as sql:
        rows = sql(
            "SELECT r.run_id,e.id,e.series_id,e.name,e.revision,b.id,b.source_run_id,i.ordinal,j.id "
            "FROM eval_experiment_items i JOIN eval_run_index r ON r.run_id=i.target_id "
            "LEFT JOIN eval_jobs j ON j.id=i.target_id "
            "JOIN eval_experiment_batches b ON b.id=i.batch_id "
            "JOIN eval_experiments e ON e.id=b.experiment_id"
            + (" WHERE r.dataset_id=?" if dataset_id else ""),
            (dataset_id,) if dataset_id else (),
        ).fetchall()
    return {
        run: {
            "experiment_id": key,
            "series_id": series,
            "name": name,
            "revision": revision,
            "batch_id": batch,
            "kind": _kind(source, job),
            "source_run_id": source,
            "ordinal": ordinal,
        }
        for run, key, series, name, revision, batch, source, ordinal, job in rows
    }


@router.post("/{key}/launch", status_code=202)
def launch(request: Request, key: Key, payload: Launch):
    store = _store(request)
    snapshot = _snapshot(store, key)
    # Queue the same plan we checked, even if the server registry is reloaded.
    plan = jobs.prepare(store, snapshot.job())
    if (
        snapshot.runner_version != plan.spec.runner_version
        or snapshot.runner_hash != plan.spec.runner_hash
        or snapshot.runner_kind != plan.agent.kind
        or snapshot.dataset_hash != plan.spec.dataset_hash
        or snapshot.evaluator != _evaluator(store, snapshot.evaluator_id)
    ):
        raise HTTPException(
            409, "Dataset, runner or evaluator changed. Save a new revision."
        )
    plan.dataset = Dataset.model_validate_json(_data(store, key))
    batch = uuid4().hex
    request.app.state.jobs.enqueue_many(
        plan, payload.repetitions, lambda sql, ids: _record(sql, key, batch, ids)
    )
    return _history(store, snapshot, batch_id=batch)[0]


@router.post("/{key}/rescore", status_code=201)
def rescore(request: Request, key: Key, payload: Rescore):
    store = _store(request)
    snapshot = _snapshot(store, key)
    with store.session() as sql:
        linked = sql(
            "SELECT 1 FROM eval_experiment_items i JOIN eval_experiment_batches b ON b.id=i.batch_id "
            "WHERE i.target_id=? AND b.experiment_id=?",
            (payload.run_id, key),
        ).fetchone()
    if not linked:
        raise LookupError("Run not found in this experiment revision")
    source = store.report(payload.run_id)
    if payload.evaluator_id == source.evaluator_id:
        raise ValueError("Select a different evaluator version")
    # Never resolve the agent or consult a potentially changed live dataset.
    data = Dataset(
        id=source.dataset_id,
        name=snapshot.dataset_name,
        cases=[r.case for r in source.results],
    )
    if (
        data.id != snapshot.dataset_id
        or case_fingerprint(data.cases) != snapshot.dataset_hash
    ):
        raise HTTPException(409, "Saved run does not match the dataset snapshot")
    report = evaluate(
        data,
        RunInput(
            dataset_id=data.id,
            version=source.version,
            predictions=[r.prediction for r in source.results],
            min_pass=source.min_pass,
            evaluator_id=payload.evaluator_id,
        ),
        evaluator=evaluators.resolve(store, payload.evaluator_id),
    )
    batch = uuid4().hex
    store.save(
        report,
        on_insert=lambda sql: _record(sql, key, batch, [report.id], source.id),
    )
    return _history(store, snapshot, batch_id=batch)[0]


def _data(store, key):
    with store.session() as sql:
        return sql(
            "SELECT d.body FROM eval_experiments e JOIN eval_experiment_data d ON d.id=e.data_id "
            "WHERE e.id=?",
            (key,),
        ).fetchone()[0]


def original_data(store, job_id):
    with store.session() as sql:
        row = sql(
            "SELECT d.body FROM eval_experiment_items i "
            "JOIN eval_experiment_batches b ON i.batch_id=b.id "
            "JOIN eval_experiments e ON b.experiment_id=e.id "
            "JOIN eval_experiment_data d ON d.id=e.data_id WHERE i.target_id=?",
            (job_id,),
        ).fetchone()
    return Dataset.model_validate_json(row[0]) if row else None


@router.get("/{key}/export")
def export(request: Request, key: Key):
    store = _store(request)
    snapshot = _snapshot(store, key)
    batches = _history(store, snapshot)
    revisions = {
        item["summary"]["evaluator_id"]
        for batch in batches
        for item in batch["items"]
        if item["summary"] and item["summary"].get("evaluator_id")
    }
    return Response(
        content=json.dumps(
            {
                "schema_version": 1,
                "experiment": snapshot.model_dump(mode="json"),
                "dataset": json.loads(_data(store, key)),
                "evaluators": [
                    _evaluator(store, k).model_dump(mode="json")
                    for k in sorted(revisions)
                ],
                "batches": batches,
            },
            ensure_ascii=False,
            indent=2,
        ),
        media_type="application/json",
        headers={
            "Content-Disposition": f'attachment; filename="experiment-{key}.json"'
        },
    )
