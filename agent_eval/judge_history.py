"""Saved organizer summaries. Never store ballot rows, raw answers or prompts."""

import json
from hashlib import sha256
from math import isclose, sqrt
from secrets import token_hex
from time import time_ns
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import Field, StringConstraints, model_validator

from . import assignments
from .models import Key, Model, Rate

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

    def check_interval(self):
        # A Wilson interval is reproducible from the two counts alone.
        if self.n and self.groups == self.n:
            z = 1.959963984540054
            mid = self.correct + z * z / 2
            half = z * sqrt(self.correct * (1 - self.correct / self.n) + z * z / 4)
            expected = [
                (mid - half) / (self.n + z * z),
                (mid + half) / (self.n + z * z),
            ]
            if (
                self.method != "Wilson"
                or self.interval is None
                or any(
                    not isclose(actual, target, abs_tol=1e-12)
                    for actual, target in zip(self.interval, expected, strict=True)
                )
            ):
                raise ValueError("Invalid Wilson interval")
        # Group membership is deliberately absent from saved summaries.
        elif (self.interval is not None or self.method is not None) and (
            self.method != "cluster bootstrap"
            or self.groups < 2
            or not 0 < self.correct < self.n
            or self.interval is None
            or self.interval[0] >= self.interval[1]
        ):
            raise ValueError("Invalid cluster interval")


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

    def fixed_range(self, left, right):
        # fixed - regressed = net. Only a baseline error that the candidate
        # got right can be fixed. Each side of zero in the bootstrap also
        # requires at least one transition in that direction.
        net = right.correct - left.correct
        low = max(0, net)
        high = min(self.n - left.correct, right.correct)
        if self.interval:
            lower, upper = self.interval
            if not lower <= self.delta <= upper:
                raise ValueError("Change is outside its interval")
            if lower < 0:
                low = max(low, net + 1)
            if upper > 0:
                low = max(low, 1)
            if self.n == self.groups:
                # With one pair per group, every draw is an integer sum / n.
                for bound in self.interval:
                    value = bound * self.n
                    if not isclose(value, round(value), abs_tol=1e-8, rel_tol=0):
                        raise ValueError("Impossible paired interval")
                if self.n == 2 and (lower, upper) != {
                    -1: (-1, 0),
                    0: (-1, 1),
                    1: (0, 1),
                }.get(net):
                    raise ValueError("Invalid two-pair interval")
        elif self.groups == self.n and self.n > 1:
            # No spread among singletons means uniformly -1, 0 or +1.
            if net == 0:
                high = 0
            elif abs(net) != self.n:
                raise ValueError("Mixed transitions require an interval")
        if low > high:
            raise ValueError("Impossible transitions for a human class")
        return low, high


class Deltas(Model):
    tpr: Delta
    tnr: Delta


class Annotation(Model):
    id: Key
    revision: Count
    status: Literal["draft", "final"]
    updated: Count | None


class Comparison(Model):
    annotation: Annotation | None = None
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
        if self.annotation and (
            self.sample != "run" or self.reviewers != 2 or self.phase != "audit"
        ):
            raise ValueError("Unexpected assignment metadata")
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
                ):
                    raise ValueError("Invalid confusion matrix")
                check_rate(rate.rate, hit, rate.n)
                rate.check_interval()
        minimum = maximum = 0
        for left, right, d in [
            (a.tpr, b.tpr, self.deltas.tpr),
            (a.tnr, b.tnr, self.deltas.tnr),
        ]:
            reason = (
                "no pairs" if not d.n else "one group" if d.groups == 1 else "no spread"
            )
            if (
                left.n != right.n
                or left.n != d.n
                or left.groups != right.groups
                or left.groups != d.groups
                or (d.delta is None) != (d.n == 0)
                or (d.n and not isclose(d.delta, right.rate - left.rate, abs_tol=1e-12))
                or (d.interval is None) != (d.method is None)
                or d.reason != (None if d.interval else reason)
                or (
                    d.interval
                    and (
                        d.groups < 2
                        or d.interval[0] >= d.interval[1]
                        or (left.correct in (0, d.n) and right.correct in (0, d.n))
                    )
                )
                or d.smallSample != (0 < d.groups < 20)
            ):
                raise ValueError("Invalid paired change")
            low, high = d.fixed_range(left, right)
            minimum += low
            maximum += high
        if not minimum <= c.fixed <= maximum:
            raise ValueError("Impossible changes across human classes")
        return self

    def status(self):
        if self.reviewers == 1 or self.counts.unresolved or not self.paired:
            return "draft"
        return self.annotation.status if self.annotation else "final"

    def scope(self):
        # Judge IDs and verdicts can vary within a series. The labelled
        # population, split, and paired class sizes must stay identical.
        return _digest(
            [
                self.phase,
                self.reviewers,
                self.sample,
                self.track,
                self.metric,
                self.total,
                self.counts.unresolved,
                self.paired,
                self.base.tpr.n,
                self.base.tpr.groups,
                self.base.tnr.groups,
                self.annotation.model_dump() if self.annotation else None,
            ]
        )


def _digest(value):
    return sha256(
        json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()


def _register(sql, team, cohort, scope):
    sql(
        "INSERT INTO eval_judge_series(team,cohort,scope) VALUES (?,?,?) "
        "ON CONFLICT(team,cohort) DO NOTHING",
        (team, cohort, scope),
    )


def init(store):
    with store.session() as sql:
        sql(
            "CREATE TABLE IF NOT EXISTS eval_judge_series ("
            "team INTEGER NOT NULL, cohort TEXT NOT NULL, scope TEXT NOT NULL, "
            "PRIMARY KEY(team,cohort))"
        )
        sql(
            "CREATE TABLE IF NOT EXISTS eval_judge_history ("
            "team INTEGER NOT NULL, id TEXT NOT NULL, saved BIGINT NOT NULL, "
            "author TEXT NOT NULL, summary TEXT NOT NULL, fingerprint TEXT NOT NULL, "
            "PRIMARY KEY(team,id))"
        )
        columns = sql("SELECT * FROM eval_judge_history LIMIT 0").description
        if not any(column[0] == "fingerprint" for column in columns):
            # Old IDs were the deduplication keys. Preserve existing links.
            sql("ALTER TABLE eval_judge_history ADD COLUMN fingerprint TEXT")
            sql("UPDATE eval_judge_history SET fingerprint=id")
        sql(
            "CREATE UNIQUE INDEX IF NOT EXISTS eval_history_unique "
            "ON eval_judge_history(team,fingerprint)"
        )
        sql(
            "CREATE INDEX IF NOT EXISTS eval_history_order ON eval_judge_history(team,saved,id)"
        )
        # Backfill series boundaries once without rewriting pre-versioning summaries.
        if not sql("SELECT 1 FROM eval_judge_series LIMIT 1").fetchone():
            for team, encoded in sql(
                "SELECT team,summary FROM eval_judge_history ORDER BY saved,id"
            ):
                try:
                    prior = Comparison.model_validate_json(encoded)
                except ValueError:
                    # Preserve older, unverified records for read-only inspection.
                    continue
                _register(sql, team, prior.cohort, prior.scope())


def _mode(request):
    return int(request.state.directory is not None)


def _entry(row):
    key, saved, author, summary = row
    return {
        "status": "legacy",
        **json.loads(summary),
        "id": key,
        "saved": saved,
        "author": author,
    }


@router.get("/{key}")
def detail(request: Request, key: Digest):
    with request.state.store.session() as sql:
        row = sql(
            "SELECT id,saved,author,summary FROM eval_judge_history WHERE team=? AND id=?",
            (_mode(request), key),
        ).fetchone()
    if not row:
        raise LookupError("Comparison unavailable in this project.")
    return _entry(row)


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
        "items": [_entry(row) for row in rows[:limit]],
        "more": len(rows) > limit,
    }


@router.post("", status_code=201)
def save(request: Request, payload: Comparison):
    identity = [payload.cohort, payload.base.info.run, payload.candidate.info.run]
    # A deleted link must not start pointing at a later save of the same pair.
    key = token_hex(32)
    team = _mode(request)
    with request.state.store.session() as sql:
        if payload.annotation:
            mark = payload.annotation
            state = assignments.annotation_state(sql, mark.id, team)
            if mark.model_dump(exclude={"id"}) != state:
                raise HTTPException(
                    412, "Votes changed. Refresh the comparison before saving."
                )
        scope = payload.scope()
        _register(sql, team, payload.cohort, scope)
        current = sql(
            "SELECT scope FROM eval_judge_series WHERE team=? AND cohort=?",
            (team, payload.cohort),
        ).fetchone()
        if current[0] != scope:
            raise ValueError("Different review populations cannot share one series")
        saved = time_ns() // 1_000_000
        data = payload.model_dump()
        data["status"] = payload.status()
        result = sql(
            "INSERT INTO eval_judge_history(team,id,saved,author,summary,fingerprint) "
            "VALUES (?,?,?,?,?,?) ON CONFLICT(team,fingerprint) DO NOTHING",
            (
                team,
                key,
                saved,
                request.state.user or "local",
                json.dumps(data, ensure_ascii=False),
                _digest(identity),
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
