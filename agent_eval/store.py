import os
import re
import sqlite3
from contextlib import contextmanager
from datetime import UTC
from pathlib import Path

from pydantic import TypeAdapter

from . import job_store, pages
from .core import calibrate, case_fingerprint
from .models import Case, Dataset, DatasetInput, Report, Summary
from .numbers import checked_json

ROOT = Path(__file__).resolve().parents[1]


def read_cases(path: Path) -> list[Case]:
    return TypeAdapter(list[Case]).validate_json(checked_json(path.read_bytes()))


def data_dir() -> Path:
    # Wheels include the distributed files under agent_eval/data.
    directory = Path(__file__).with_name("data")
    return directory if (directory / "demo.json").is_file() else ROOT / "data"


def builtins() -> dict[str, Dataset]:
    directory = data_dir()
    return {
        key: Dataset(id=key, name=name, cases=read_cases(directory / f"{key}.json"))
        for key, name in (("demo", "Vacancy search"), ("internhub", "InternHub"))
    }


def identify(payload: DatasetInput, catalog: dict[str, Dataset]) -> Dataset:
    key = case_fingerprint(payload.cases)
    for dataset in catalog.values():
        if case_fingerprint(dataset.cases) == key:
            return dataset
    return Dataset(id=key, name=payload.name, cases=payload.cases)


def info(dataset: Dataset):
    return {"id": dataset.id, "name": dataset.name, "count": len(dataset.cases)}


def _utc(stamp):
    return (
        stamp.astimezone(UTC).isoformat()
        if stamp.tzinfo
        else stamp.replace(tzinfo=UTC).isoformat()
    )


def _index_run(sql, run):
    sql(
        "INSERT INTO eval_run_index(run_id,dataset_id,created) VALUES (?,?,?) "
        "ON CONFLICT(run_id) DO NOTHING",
        (run.id, run.dataset_id, _utc(run.created_at)),
    )


class Store:
    def __init__(self, *, sqlite_path=None, project_id=None, database_url=None):
        self.catalog = builtins()
        self.dsn = (
            None
            if sqlite_path is not None
            else database_url or os.getenv("DATABASE_URL")
        )
        self.path = sqlite_path or os.getenv("EVAL_SQLITE", "agent-eval.sqlite3")
        self.schema = None
        if project_id is not None:
            # Only persisted, server-generated project IDs may reach the filesystem
            # or SQL identifiers. Never use a project name or a request header here.
            if not re.fullmatch("[0-9a-f]{32}", project_id):
                raise ValueError("Invalid project ID")
            if self.dsn:
                self.schema = "eval_project_" + project_id
            else:
                self.path = f"{self.path}.{project_id}.sqlite3"
        with self.session() as execute:
            if self.schema:
                execute(f'CREATE SCHEMA IF NOT EXISTS "{self.schema}"')
            if not self.dsn:
                execute("PRAGMA journal_mode=WAL")
            execute(
                "CREATE TABLE IF NOT EXISTS eval_datasets (id TEXT PRIMARY KEY, body TEXT NOT NULL)"
            )
            execute(
                "CREATE TABLE IF NOT EXISTS eval_runs "
                "(id TEXT PRIMARY KEY, created TEXT NOT NULL, "
                "summary TEXT NOT NULL, body TEXT NOT NULL)"
            )
            execute(
                "CREATE TABLE IF NOT EXISTS eval_labels "
                "(run_id TEXT, case_id TEXT, human_ok INTEGER, PRIMARY KEY(run_id, case_id))"
            )

            pages.create_index_tables(execute)
            execute(
                "CREATE TABLE IF NOT EXISTS eval_run_index "
                "(run_id TEXT PRIMARY KEY REFERENCES eval_runs(id) ON DELETE CASCADE, "
                "dataset_id TEXT NOT NULL, created TEXT NOT NULL)"
            )
            execute(
                "CREATE INDEX IF NOT EXISTS eval_run_dataset "
                "ON eval_run_index(dataset_id,created,run_id)"
            )
            for (summary,) in execute(
                "SELECT summary FROM eval_runs r WHERE NOT EXISTS "
                "(SELECT 1 FROM eval_run_index i WHERE i.run_id=r.id)"
            ):
                _index_run(execute, Summary.model_validate_json(summary))
            execute(
                "CREATE TABLE IF NOT EXISTS eval_catalog (id TEXT PRIMARY KEY, name TEXT NOT NULL, size INTEGER NOT NULL)"
            )
            missing = execute(
                "SELECT body FROM eval_datasets WHERE id NOT IN (SELECT id FROM eval_catalog)"
            ).fetchall()
            for (body,) in missing:
                self.index_dataset(execute, Dataset.model_validate_json(body))
        job_store.create_tables(self)

    def project(self, key: str):
        return Store(
            project_id=key,
            database_url=self.dsn,
            sqlite_path=None if self.dsn else self.path,
        )

    @staticmethod
    def index_dataset(execute, dataset):
        execute(
            "INSERT INTO eval_catalog VALUES (?,?,?) ON CONFLICT(id) DO NOTHING",
            (dataset.id, dataset.name, len(dataset.cases)),
        )

    @contextmanager
    def session(self):
        if self.dsn:
            import psycopg

            conn = psycopg.connect(self.dsn)
        else:
            conn = sqlite3.connect(self.path, timeout=10)
        try:
            with conn:
                if self.schema:
                    # Do not fall back to public when a project table is missing.
                    conn.execute(f'SET LOCAL search_path TO "{self.schema}"')
                yield lambda sql, params=(): conn.execute(
                    sql.replace("?", "%s") if self.dsn else sql, params
                )
        finally:
            conn.close()

    def datasets(self):
        with self.session() as execute:
            custom = execute(
                "SELECT id,name,size FROM eval_catalog ORDER BY name,id"
            ).fetchall()
        return [info(item) for item in self.catalog.values()] + [
            {"id": key, "name": name, "count": count} for key, name, count in custom
        ]

    def add_dataset(self, payload: DatasetInput):
        dataset = identify(payload, self.catalog)
        if dataset.id in self.catalog:
            return info(dataset)
        with self.session() as execute:
            execute(
                "INSERT INTO eval_datasets VALUES (?, ?) ON CONFLICT(id) DO NOTHING",
                (dataset.id, dataset.model_dump_json()),
            )
            row = execute(
                "SELECT body FROM eval_datasets WHERE id = ?", (dataset.id,)
            ).fetchone()
            stored = Dataset.model_validate_json(row[0])
            self.index_dataset(execute, stored)
        return info(stored)

    def dataset(self, key: str) -> Dataset:
        if key in self.catalog:
            return self.catalog[key]
        with self.session() as execute:
            row = execute(
                "SELECT body FROM eval_datasets WHERE id = ?", (key,)
            ).fetchone()
        if row is None:
            raise LookupError("dataset not found")
        return Dataset.model_validate_json(row[0])

    def save(self, report: Report, *, if_absent=False, on_insert=None):
        summary = report.model_dump_json(include=set(Summary.model_fields))
        with self.session() as execute:
            inserted = execute(
                "INSERT INTO eval_runs VALUES (?, ?, ?, ?)"
                + (" ON CONFLICT(id) DO NOTHING" if if_absent else ""),
                (
                    report.id,
                    _utc(report.created_at),
                    summary,
                    report.model_dump_json(),
                ),
            )
            if not inserted.rowcount:
                body = execute(
                    "SELECT body FROM eval_runs WHERE id=?", (report.id,)
                ).fetchone()[0]
                stored = Report.model_validate_json(body)
                exclude = {
                    "results": {"__all__": {"human_ok"}},
                    "calibration": True,
                    "export_status": True,
                    "export_error": True,
                }
                if stored.model_dump(exclude=exclude) != report.model_dump(
                    exclude=exclude
                ):
                    raise ValueError("run ID conflicts with existing history")
                return
            if (
                if_absent
                and execute(
                    "SELECT 1 FROM eval_jobs WHERE id=?", (report.id,)
                ).fetchone()
            ):
                raise ValueError("run ID is reserved by a job")
            _index_run(execute, report)
            pages.index_report(execute, report)
            if on_insert is not None:
                on_insert(execute)
            for item in report.results:
                if item.human_ok is not None:
                    execute(
                        "INSERT INTO eval_labels VALUES (?,?,?)",
                        (report.id, item.case.id, int(item.human_ok)),
                    )

    def update_export(self, report: Report):
        with self.session() as execute:
            execute(
                "UPDATE eval_runs SET body=?,summary=? WHERE id=?",
                (
                    report.model_dump_json(),
                    report.model_dump_json(include=set(Summary.model_fields)),
                    report.id,
                ),
            )
            execute(
                "UPDATE eval_headers SET header=? WHERE run_id=?",
                (pages.header(report), report.id),
            )

    def page(self, key, **options):
        # Build any missing legacy indexes outside the consistent read transaction.
        with self.session() as sql:
            _, header = pages.read_header(sql, key)
            baseline = options.get("baseline_id")
            if baseline is None:
                baseline = header.get("baseline_id")
            if baseline:
                pages.read_header(sql, baseline)
        with self.session() as sql:
            sql(
                "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ"
                if self.dsn
                else "BEGIN"
            )
            return pages.page(sql, key, **options)

    def runs(self):
        with self.session() as execute:
            rows = execute(
                "SELECT summary FROM eval_runs ORDER BY created DESC"
            ).fetchall()
        return [Summary.model_validate_json(body) for (body,) in rows]

    def report(self, key: str) -> Report:
        with self.session() as execute:
            row = execute("SELECT body FROM eval_runs WHERE id = ?", (key,)).fetchone()
            if row is None:
                raise LookupError("run not found")
            labels = dict(
                execute(
                    "SELECT case_id, human_ok FROM eval_labels WHERE run_id = ?", (key,)
                ).fetchall()
            )
        report = Report.model_validate_json(row[0])
        for result in report.results:
            label = labels.get(result.case.id)
            result.human_ok = None if label is None else bool(label)
        report.calibration = calibrate(report.results)
        return report

    def patch_label(self, key: str, case_id: str, value: bool | None):
        with self.session() as execute:
            pages.read_header(execute, key)
            result = execute(
                "SELECT model_error FROM eval_results WHERE run_id=? AND case_id=?",
                (key, case_id),
            ).fetchone()
            if result is None:
                raise LookupError("case not found")
            if result[0]:
                raise ValueError("cannot label a failed prediction")
            execute(
                "INSERT INTO eval_labels VALUES (?, ?, ?) ON CONFLICT(run_id, case_id) "
                "DO UPDATE SET human_ok = excluded.human_ok",
                (key, case_id, None if value is None else int(value)),
            )
            labelled, calibration, groups = pages.progress(execute, key)
        return {
            "human_ok": value,
            "labelled": labelled,
            "calibration": calibration,
            "calibration_groups": groups,
        }

    def label(self, key: str, case_id: str, value: bool | None) -> Report:
        self.patch_label(key, case_id, value)
        return self.report(key)
