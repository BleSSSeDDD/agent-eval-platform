"""Saved organizer summaries. Never store ballot rows, raw answers or prompts."""

import json
from hashlib import sha256
from math import isclose
from time import time_ns
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import Field, StringConstraints, model_validator

from .models import Model, Rate

router = APIRouter(prefix="/api/judge-history", tags=["Judge comparisons"])
Digest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
Label = Annotated[
    str, StringConstraints(min_length=1, max_length=256, pattern=r"[^\s]")
]
Count = Annotated[int, Field(ge=0, le=2**53 - 1)]
Change = Annotated[float, Field(ge=-1, le=1)]


class Judge(Model):
    run: Label
    model: Label | None
    evaluatorId: Label | None = None
    evaluatorName: Label | None = None
    evaluatorVersion: int | None = Field(default=None, ge=1)
    source: Label
    version: Label

    @model_validator(mode="after")
    def identified(self):
        if not self.model and not self.evaluatorId:
            raise ValueError("Missing judge identity")
        if (self.evaluatorId is None) != (self.evaluatorName is None) or (
            self.evaluatorId is None
        ) != (self.evaluatorVersion is None):
            raise ValueError("Incomplete evaluator identity")
        return self


def check_rate(actual, hits, total):
    if hits > total or (actual is None) != (total == 0):
        raise ValueError("Counts and rates disagree")
    if total and not isclose(actual, hits / total, abs_tol=1e-12):
        raise ValueError("Counts and rates disagree")


class Coverage(Model):
    scored: Count
    total: Count
    rate: Rate | None


class ClassRate(Model):
    correct: Count
    n: Count
    rate: Rate | None
    groups: Count
    interval: list[Rate] | None = Field(min_length=2, max_length=2)
    method: Literal["Wilson", "cluster bootstrap"] | None


class Side(Model):
    info: Judge
    coverage: Coverage
    missing: Count
    tp: Count
    tn: Count
    fp: Count
    fn: Count
    tpr: ClassRate
    tnr: ClassRate


class Counts(Model):
    fixed: Count
    regressed: Count
    unchanged: Count
    unscored: Count
    unresolved: Count


class Delta(Model):
    n: Count
    groups: Count
    delta: Change | None
    interval: list[Change] | None = Field(min_length=2, max_length=2)
    reason: Literal["no pairs", "one group", "no spread"] | None
    method: Literal["paired cluster bootstrap"] | None
    smallSample: bool


class Deltas(Model):
    tpr: Delta
    tnr: Delta


class Comparison(Model):
    cohort: Digest
    title: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)
    ]
    phase: Literal["audit", "train", "dev", "test"]
    reviewers: int = Field(ge=1, le=2)
    sample: Literal["run", "random", "selected"]
    track: Label
    metric: Literal["answer", "truthful"]
    total: Count
    paired: Count
    base: Side
    candidate: Side
    counts: Counts
    deltas: Deltas
    coverageDropped: bool

    @model_validator(mode="after")
    def consistent(self):
        a, b, c = self.base, self.candidate, self.counts
        if (
            a.info.run == b.info.run
            or self.total == 0
            or (self.sample == "run") != (self.metric == "answer")
            or self.paired != c.fixed + c.regressed + c.unchanged
            or self.total != self.paired + c.unscored + c.unresolved
            or self.coverageDropped != (b.coverage.scored < a.coverage.scored)
            or b.tp + b.tn - a.tp - a.tn != c.fixed - c.regressed
            or c.fixed > a.fn + a.fp
            or c.regressed > a.tp + a.tn
            or a.coverage.scored + b.coverage.scored > self.paired + a.coverage.total
        ):
            raise ValueError("Inconsistent comparison")
        for side in (a, b):
            cov = side.coverage
            check_rate(cov.rate, cov.scored, cov.total)
            if (
                cov.total != self.total - c.unresolved
                or cov.scored < self.paired
                or not cov.total - cov.scored <= side.missing <= self.total - cov.scored
                or side.tpr.n + side.tnr.n != self.paired
            ):
                raise ValueError("Invalid coverage")
            for rate, hit, miss in [
                (side.tpr, side.tp, side.fn),
                (side.tnr, side.tn, side.fp),
            ]:
                if (
                    rate.n != hit + miss
                    or rate.correct != hit
                    or not int(rate.n > 0) <= rate.groups <= rate.n
                    or (rate.interval is None) != (rate.method is None)
                    or (
                        rate.interval
                        and (not rate.n or rate.interval[0] > rate.interval[1])
                    )
                ):
                    raise ValueError("Invalid confusion matrix")
                check_rate(rate.rate, hit, rate.n)
        for left, right, d in [
            (a.tpr, b.tpr, self.deltas.tpr),
            (a.tnr, b.tnr, self.deltas.tnr),
        ]:
            if (
                left.n != right.n
                or left.n != d.n
                or left.groups != right.groups
                or left.groups != d.groups
                or (d.delta is None) != (d.n == 0)
                or (d.n and not isclose(d.delta, right.rate - left.rate, abs_tol=1e-12))
                or (d.interval is None) != (d.method is None)
                or (d.interval is None) != (d.reason is not None)
                or (d.interval and (d.groups < 2 or d.interval[0] > d.interval[1]))
                or d.smallSample != (0 < d.groups < 20)
            ):
                raise ValueError("Invalid paired change")
        return self


def init(store):
    with store.session() as sql:
        sql(
            "CREATE TABLE IF NOT EXISTS eval_judge_history ("
            "team INTEGER NOT NULL, id TEXT NOT NULL, saved BIGINT NOT NULL, "
            "author TEXT NOT NULL, summary TEXT NOT NULL, PRIMARY KEY(team,id))"
        )
        sql(
            "CREATE INDEX IF NOT EXISTS eval_history_order ON eval_judge_history(team,saved,id)"
        )


def _mode(request):
    return int(request.state.directory is not None)


@router.get("")
def history(
    request: Request,
    before: Count | None = None,
    cursor: Digest | None = None,
    limit: int = Query(50, ge=1, le=100),
):
    if (before is None) != (cursor is None):
        raise ValueError("Specify both cursor fields")
    args = [_mode(request)]
    query = "SELECT id,saved,author,summary FROM eval_judge_history WHERE team=? "
    if before is not None:
        query += "AND (saved,id) < (?,?) "
        args.extend([before, cursor])
    with request.state.store.session() as sql:
        rows = sql(
            query + "ORDER BY saved DESC,id DESC LIMIT ?", (*args, limit + 1)
        ).fetchall()
    return {
        "items": [
            dict(json.loads(summary), id=key, saved=saved, author=author)
            for key, saved, author, summary in rows[:limit]
        ],
        "more": len(rows) > limit,
    }


@router.post("", status_code=201)
def save(request: Request, payload: Comparison):
    identity = [payload.cohort, payload.base.info.run, payload.candidate.info.run]
    key = sha256(
        json.dumps(identity, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()
    saved = time_ns() // 1_000_000
    with request.state.store.session() as sql:
        result = sql(
            "INSERT INTO eval_judge_history(team,id,saved,author,summary) VALUES (?,?,?,?,?) "
            "ON CONFLICT(team,id) DO NOTHING",
            (
                _mode(request),
                key,
                saved,
                request.state.user or "local",
                payload.model_dump_json(),
            ),
        )
        if not result.rowcount:
            raise HTTPException(409, "This comparison is already saved.")
    return {"id": key, "saved": saved}


@router.delete("/{key}", status_code=204)
def delete(request: Request, key: Digest):
    with request.state.store.session() as sql:
        removed = sql(
            "DELETE FROM eval_judge_history WHERE team=? AND id=? AND (author=? OR ?=1)",
            (
                _mode(request),
                key,
                request.state.user or "local",
                int(request.state.role == "admin"),
            ),
        )
        if not removed.rowcount:
            raise LookupError("Comparison unavailable or owned by another user.")
    return Response(status_code=204)
