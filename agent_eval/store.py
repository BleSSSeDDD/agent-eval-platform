import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path

from pydantic import TypeAdapter

from .core import calibrate, case_fingerprint
from .models import Case, Dataset, DatasetInput, Report, Summary

ROOT = Path(__file__).resolve().parents[1]


def read_cases(path: Path) -> list[Case]:
    return TypeAdapter(list[Case]).validate_json(path.read_bytes())


def builtins() -> dict[str, Dataset]:
    return {
        key: Dataset(id=key, name=name, cases=read_cases(ROOT / "data" / f"{key}.json"))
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


class Store:
    def __init__(self):
        self.catalog = builtins()
        self.dsn = os.getenv("DATABASE_URL")
        self.path = os.getenv("EVAL_SQLITE", "agent-eval.sqlite3")
        with self.session() as execute:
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

    @contextmanager
    def session(self):
        if self.dsn:
            import psycopg

            conn = psycopg.connect(self.dsn)
        else:
            conn = sqlite3.connect(self.path, timeout=10)
        try:
            with conn:
                yield lambda sql, params=(): conn.execute(
                    sql.replace("?", "%s") if self.dsn else sql, params
                )
        finally:
            conn.close()

    def datasets(self):
        with self.session() as execute:
            custom = execute("SELECT body FROM eval_datasets").fetchall()
        return [info(item) for item in self.catalog.values()] + [
            info(Dataset.model_validate_json(body)) for (body,) in custom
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
            row = execute("SELECT body FROM eval_datasets WHERE id = ?", (dataset.id,)).fetchone()
        return info(Dataset.model_validate_json(row[0]))

    def dataset(self, key: str) -> Dataset:
        if key in self.catalog:
            return self.catalog[key]
        with self.session() as execute:
            row = execute("SELECT body FROM eval_datasets WHERE id = ?", (key,)).fetchone()
        if row is None:
            raise LookupError("dataset not found")
        return Dataset.model_validate_json(row[0])

    def save(self, report: Report):
        summary = report.model_dump_json(include=set(Summary.model_fields))
        with self.session() as execute:
            execute(
                "INSERT INTO eval_runs VALUES (?, ?, ?, ?)",
                (report.id, report.created_at.isoformat(), summary, report.model_dump_json()),
            )

    def runs(self):
        with self.session() as execute:
            rows = execute("SELECT summary FROM eval_runs ORDER BY created DESC").fetchall()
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

    def label(self, key: str, case_id: str, value: bool | None) -> Report:
        report = self.report(key)
        result = next((item for item in report.results if item.case.id == case_id), None)
        if result is None:
            raise LookupError("case not found")
        if result.error is not None:
            raise ValueError("cannot label a failed prediction")
        with self.session() as execute:
            execute(
                "INSERT INTO eval_labels VALUES (?, ?, ?) ON CONFLICT(run_id, case_id) "
                "DO UPDATE SET human_ok = excluded.human_ok",
                (key, case_id, None if value is None else int(value)),
            )
        return self.report(key)
