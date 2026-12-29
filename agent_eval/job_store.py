"""Transactional case checkpoints shared by SQLite and PostgreSQL."""

from datetime import UTC, datetime

from fastapi import HTTPException
from pydantic import Field

from .models import Key, Model, Name, Prediction, Rate, Result


class JobInput(Model):
    dataset_id: Key
    runner: Key
    version: Name | None = None
    min_pass: Rate = 1.0
    judge: bool = False
    evaluator_id: Key | None = None
    baseline_id: Key | None = None
    concurrency: int = Field(default=2, ge=1, le=8)


class Spec(JobInput):
    version: Name
    runner_version: Name
    runner_hash: str | None = None
    judge_model: str | None
    evaluator_name: Name | None = None
    evaluator_version: int | None = None
    total: int
    dataset_hash: str
    retry_of: Key | None = None


def now():
    return datetime.now(UTC).isoformat()


def create_tables(store):
    with store.session() as sql:
        sql(
            "CREATE TABLE IF NOT EXISTS eval_jobs ("
            "id TEXT PRIMARY KEY, spec TEXT NOT NULL, created_at TEXT NOT NULL, "
            "updated_at TEXT NOT NULL, status TEXT NOT NULL, completed INTEGER NOT NULL, "
            "errors INTEGER NOT NULL, message TEXT)"
        )
        sql(
            "CREATE TABLE IF NOT EXISTS eval_job_steps ("
            "job_id TEXT NOT NULL, case_id TEXT NOT NULL, prediction TEXT, "
            "result TEXT, issue TEXT, PRIMARY KEY(job_id, case_id))"
        )


def init(store):
    with store.session() as sql:
        # The report ID is reserved at submission. A process may have exited after
        # committing the report but before acknowledging it or exporting traces.
        sql(
            "UPDATE eval_jobs SET status='completed', updated_at=? "
            "WHERE status='finishing' AND id IN (SELECT id FROM eval_runs)",
            (now(),),
        )
        sql(
            "UPDATE eval_jobs SET status='interrupted', updated_at=? "
            "WHERE status IN ('queued','running','cancelling','finishing')",
            (now(),),
        )


def insert_sql(sql, key, spec):
    stamp = now()
    done = 0
    if spec.retry_of:
        # Preserve exact results (including ordinary failed assertions) and
        # good predictions that only need another attempt at judging.
        sql(
            "INSERT INTO eval_job_steps(job_id,case_id,prediction,result) "
            "SELECT ?,case_id,prediction,CASE WHEN issue IS NULL THEN result END "
            "FROM eval_job_steps WHERE job_id=? "
            "AND (issue IS NULL OR prediction IS NOT NULL)",
            (key, spec.retry_of),
        )
        done = sql(
            "SELECT COUNT(result) FROM eval_job_steps WHERE job_id=?", (key,)
        ).fetchone()[0]
    sql(
        "INSERT INTO eval_jobs (id,spec,created_at,updated_at,status,completed,errors) "
        "VALUES (?,?,?,?,'queued',?,0)",
        (key, spec.model_dump_json(), stamp, stamp, done),
    )


def insert(store, key, spec):
    with store.session() as sql:
        insert_sql(sql, key, spec)


def transition(store, key, previous, status, message=None):
    with store.session() as sql:
        change = sql(
            "UPDATE eval_jobs SET status=?,updated_at=?,message=? WHERE id=? AND status=?",
            (status, now(), message, key, previous),
        )
        if not change.rowcount:
            raise HTTPException(409, "Job status changed. Refresh and try again.")


_COLUMNS = "id,spec,created_at,updated_at,status,completed,errors,message"


def _summary(row):
    key, spec, created, updated, status, completed, errors, message = row
    return {
        **Spec.model_validate_json(spec).model_dump(),
        "id": key,
        "created_at": created,
        "updated_at": updated,
        "status": status,
        "completed": completed,
        "errors": errors,
        "message": message,
        "run_id": key if status == "completed" else None,
    }


def recent(store, offset, limit):
    with store.session() as sql:
        rows = sql(
            f"SELECT {_COLUMNS} FROM eval_jobs ORDER BY created_at DESC,id DESC "
            "LIMIT ? OFFSET ?",
            (limit, offset),
        ).fetchall()
    return [_summary(row) for row in rows]


def get(store, key):
    with store.session() as sql:
        row = sql(f"SELECT {_COLUMNS} FROM eval_jobs WHERE id=?", (key,)).fetchone()
        if row is None:
            raise LookupError("Job not found")
        errors = sql(
            "SELECT case_id,issue FROM eval_job_steps WHERE job_id=? "
            "AND issue IS NOT NULL ORDER BY case_id LIMIT 20",
            (key,),
        ).fetchall()
    return {**_summary(row), "issues": dict(errors)}


def checkpoints(store, key):
    with store.session() as sql:
        rows = sql(
            "SELECT case_id,prediction,result FROM eval_job_steps WHERE job_id=?",
            (key,),
        ).fetchall()
    return {
        case_id: Result.model_validate_json(result)
        if result is not None
        else Prediction.model_validate_json(prediction)
        for case_id, prediction, result in rows
    }


def save_prediction(store, key, prediction):
    with store.session() as sql:
        sql(
            "INSERT INTO eval_job_steps(job_id,case_id,prediction) VALUES (?,?,?)",
            (key, prediction.id, prediction.model_dump_json()),
        )


def save_result(store, key, result):
    issue = result.error or result.judge_error
    retryable = result.prediction.model_dump_json() if result.judge_error else None
    with store.session() as sql:
        sql(
            "INSERT INTO eval_job_steps(job_id,case_id,prediction,result,issue) "
            "VALUES (?,?,?,?,?) ON CONFLICT(job_id,case_id) DO UPDATE SET "
            "result=excluded.result, prediction=excluded.prediction, issue=excluded.issue",
            (key, result.case.id, retryable, result.model_dump_json(), issue),
        )
        sql(
            "UPDATE eval_jobs SET updated_at=?, completed=completed+1, errors=errors+? "
            "WHERE id=?",
            (now(), int(issue is not None), key),
        )
