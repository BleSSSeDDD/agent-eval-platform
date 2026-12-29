"""Immutable evaluator revisions. Python callables are registered by the host only."""

import os
import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from pydantic import Field, StringConstraints, TypeAdapter, model_validator

from .core import canonical, check
from .integrations import Ollama
from .models import Case, Key, Model, Name, Prediction, Rate, Result

router = APIRouter(prefix="/api/evaluators", tags=["Evaluators"])
Metric = Callable[[Case, Prediction], float]
_metrics: dict[tuple[str, str], Metric] = {}
_key = TypeAdapter(Key)
_score = TypeAdapter(Rate)


def register_metric(name: str, version: str, function: Metric) -> None:
    """Call at server startup. Change version when the implementation changes."""
    key = _key.validate_python(name), _key.validate_python(version)
    if key in _metrics or not callable(function):
        raise ValueError("metric must be callable and registered only once per version")
    _metrics[key] = function


def _text(value):
    return value if isinstance(value, str) else canonical(value)


def _overlap(case, prediction, tokens):
    reference, actual = tokens(case.expected), tokens(prediction.output)
    total = reference.total() + actual.total()
    if not total:
        return float(case.expected == prediction.output)
    return 2 * (reference & actual).total() / total


def _token_f1(case, prediction):
    def tokens(value):
        return Counter(re.findall(r"\w+", _text(value).casefold()))

    return _overlap(case, prediction, tokens)


def _token_f1_v2(case, prediction):
    # Serializing JSON as words loses types and associations between fields.
    if not isinstance(case.expected, str) or not isinstance(prediction.output, str):
        return float(canonical(case.expected) == canonical(prediction.output))

    def tokens(value):
        text = value.casefold().replace("−", "-")
        return Counter(re.findall(r"[+-]?\d+(?:[.,]\d+)?(?:e[+-]?\d+)?%?|\w+", text))

    return _overlap(case, prediction, tokens)


register_metric("token-f1", "2", _token_f1_v2)
register_metric("token-f1", "1", _token_f1)


def models():
    names = [os.getenv("OLLAMA_MODEL", ""), *os.getenv("OLLAMA_MODELS", "").split(",")]
    return list(dict.fromkeys(name.strip() for name in names if name.strip()))


class Offline(Model):
    kind: Literal["offline"]
    rule: Literal["exact", "contains", "keywords"]
    case_sensitive: bool = False
    keywords: list[Name] = Field(default_factory=list, max_length=100)
    threshold: Rate = 1.0

    @model_validator(mode="after")
    def check_keywords(self):
        if (self.rule == "keywords") != bool(self.keywords):
            raise ValueError("supply keywords only for the keywords rule")
        if len(set(map(self.normalize, self.keywords))) != len(self.keywords):
            raise ValueError("keywords must be unique")
        return self

    def normalize(self, text):
        return text if self.case_sensitive else text.casefold()

    def measure(self, case, prediction):
        if self.rule == "exact":
            # Object keys identify fields. Only string values can ignore case.
            def normalized(value):
                if isinstance(value, dict):
                    return {key: normalized(item) for key, item in value.items()}
                if isinstance(value, list):
                    return [normalized(item) for item in value]
                return self.normalize(value) if isinstance(value, str) else value

            return float(
                canonical(normalized(case.expected))
                == canonical(normalized(prediction.output))
            )
        actual = self.normalize(_text(prediction.output))
        if self.rule == "contains":
            expected = self.normalize(_text(case.expected))
            return float(expected in actual if expected else not actual)
        return sum(self.normalize(k) in actual for k in self.keywords) / len(
            self.keywords
        )


class PythonMetric(Model):
    kind: Literal["python"]
    metric: Key
    metric_version: Key
    threshold: Rate = 1.0


class Rubric(Model):
    kind: Literal["ollama"]
    model: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)
    ]
    rubric: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=8000)
    ]


Config = Annotated[Offline | PythonMetric | Rubric, Field(discriminator="kind")]


class Draft(Model):
    name: Name
    config: Config
    previous_id: Key | None = None


class Trial(Model):
    config: Config
    case: Case
    prediction: Prediction


class Revision(Draft):
    id: Key
    version: int = Field(ge=1)
    created_at: datetime

    def summary(self):
        try:
            _bind(self)
            available = True
        except ValueError:
            available = False
        return {**self.model_dump(), "kind": self.config.kind, "available": available}


@dataclass(frozen=True)
class Evaluator:
    id: str
    name: str
    version: int
    threshold: float
    metric: Metric | None = None
    judge: Ollama | None = None

    @property
    def model(self):
        return self.judge.model if self.judge else None

    def score(self, case, prediction):
        if self.judge:
            verdict = self.judge(case, prediction)
            return float(verdict.passed), verdict.reason
        # A plugin may mutate its arguments. Keep evidence independent of it.
        raw = self.metric(case.model_copy(deep=True), prediction.model_copy(deep=True))
        score = _score.validate_python(raw, strict=True)
        return score, f"Score {score} · minimum {self.threshold}"


def _bind(revision):
    config = revision.config
    identity = revision.id, revision.name, revision.version
    if isinstance(config, Rubric):
        if config.model not in models():
            raise ValueError(
                "model unavailable. Configure OLLAMA_MODEL or OLLAMA_MODELS"
            )
        return Evaluator(
            *identity, 1.0, judge=Ollama(model=config.model, rubric=config.rubric)
        )
    # Old zero-threshold revisions stay readable, but cannot grade new runs.
    if config.threshold == 0:
        raise ValueError("Evaluator threshold must be greater than zero.")
    if isinstance(config, PythonMetric):
        metric = _metrics.get((config.metric, config.metric_version))
        if metric is None:
            raise ValueError("Python metric version unavailable on this server")
    else:
        metric = config.measure
    return Evaluator(*identity, config.threshold, metric=metric)


def init(store):
    with store.session() as sql:
        sql(
            "CREATE TABLE IF NOT EXISTS eval_evaluators (id TEXT PRIMARY KEY, "
            "series TEXT NOT NULL, version INTEGER NOT NULL, body TEXT NOT NULL, "
            "UNIQUE(series,version))"
        )


def _revision(sql, key):
    row = sql("SELECT body FROM eval_evaluators WHERE id=?", (key,)).fetchone()
    if not row:
        raise LookupError("Evaluator version not found")
    return Revision.model_validate_json(row[0])


def revision(store, key: str) -> Revision:
    """Read the saved configuration even when its model or metric is unavailable."""
    with store.session() as sql:
        return _revision(sql, key)


def resolve(store, key: str | None) -> Evaluator | None:
    return _bind(revision(store, key)) if key is not None else None


def _store(request):
    return getattr(request.state, "store", request.app.state.store)


@router.get("/options")
def options():
    return {
        "metrics": [{"name": n, "version": v} for n, v in sorted(_metrics)],
        "models": models(),
    }


@router.get("")
def revisions(request: Request):
    with _store(request).session() as sql:
        rows = sql(
            "SELECT body FROM eval_evaluators ORDER BY series,version DESC"
        ).fetchall()
    return [Revision.model_validate_json(body).summary() for (body,) in rows]


@router.get("/{key}")
def get(request: Request, key: Key):
    return revision(_store(request), key).summary()


@router.post("", status_code=201)
def publish(request: Request, payload: Draft):
    with _store(request).session() as sql:
        previous = _revision(sql, payload.previous_id) if payload.previous_id else None
        if previous and previous.name != payload.name:
            raise ValueError("use the same name when publishing a new version")
        revision = Revision(
            **payload.model_dump(),
            id=uuid4().hex,
            version=previous.version + 1 if previous else 1,
            created_at=datetime.now(UTC),
        )
        _bind(revision)
        # One writer wins even if two editors open the same revision.
        inserted = sql(
            "INSERT INTO eval_evaluators (id,series,version,body) VALUES (?,?,?,?) "
            "ON CONFLICT(series,version) DO NOTHING",
            (
                revision.id,
                revision.name.casefold(),
                revision.version,
                revision.model_dump_json(),
            ),
        )
        if not inserted.rowcount:
            raise HTTPException(
                409, "Version already exists. Open the latest version or rename."
            )
    return revision.summary()


@router.post("/test")
def test_draft(payload: Trial) -> Result:
    if payload.case.id != payload.prediction.id:
        raise ValueError("case and prediction IDs must match")
    draft = Revision(
        name="Draft",
        id="draft",
        version=1,
        config=payload.config,
        created_at=datetime.now(UTC),
    )
    return check(payload.case, payload.prediction, evaluator=_bind(draft))
