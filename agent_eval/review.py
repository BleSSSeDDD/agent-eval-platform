"""Independent human decisions and explicit publication to a run's shared label."""

import json
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import Field, StringConstraints

from . import pages
from .models import Key, Model, Result

router = APIRouter(prefix="/api/review", tags=["Human review"])

Alias = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=1, max_length=64, pattern=r"^[^\p{Cc}]+$"
    ),
]
Count = Annotated[int, Field(ge=0, le=2**53 - 1)]


class Decision(Model):
    reviewer: Alias | None = None
    revision: Count
    human_ok: bool | None
    comment: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True, max_length=4000, pattern=r"^[^\x00]*$"
        ),
    ] = ""


class Publication(Model):
    correct: Count
    incorrect: Count
    previous: bool | None


def init(store):
    with store.session() as sql:
        sql(
            "CREATE TABLE IF NOT EXISTS eval_reviews ("
            "run_id TEXT NOT NULL, case_id TEXT NOT NULL, reviewer TEXT NOT NULL, "
            "human_ok INTEGER, comment TEXT NOT NULL, revision INTEGER NOT NULL, "
            "updated_at TEXT NOT NULL, PRIMARY KEY(run_id,case_id,reviewer))"
        )


def _identity(request, alias):
    # Local aliases must never grant access to signed-in users' decisions, even
    # if a workspace later switches between local and authenticated operation.
    user = getattr(request.state, "user", None)
    if user is not None:
        if alias is not None and user != alias:
            raise HTTPException(403, "Use your signed-in reviewer identity.")
        return "user:" + user
    return "local:" + alias if alias else None


def _store(request):
    return getattr(request.state, "store", request.app.state.store)


def _author(identity):
    kind, name = identity.split(":", 1)
    return {"reviewer": name, "local": kind == "local"}


def _agreement(sql, key):
    # One row per unordered pair. Both marginals are restricted to their shared
    # cases. A missing decision is never an implicit negative vote.
    rows = sql(
        "SELECT a.reviewer,b.reviewer,COUNT(*),"
        "SUM(CASE WHEN a.human_ok=b.human_ok THEN 1 ELSE 0 END),"
        "SUM(a.human_ok),SUM(b.human_ok) FROM eval_reviews a JOIN eval_reviews b "
        "ON b.run_id=a.run_id AND b.case_id=a.case_id AND b.reviewer>a.reviewer "
        "WHERE a.run_id=? AND a.human_ok IS NOT NULL AND b.human_ok IS NOT NULL "
        "GROUP BY a.reviewer,b.reviewer ORDER BY a.reviewer,b.reviewer",
        (key,),
    ).fetchall()
    pairs = []
    for left, right, shared, agreed, pos_a, pos_b in rows:
        chance = pos_a * pos_b + (shared - pos_a) * (shared - pos_b)
        denominator = shared**2 - chance
        pairs.append(
            {
                "left": _author(left),
                "right": _author(right),
                "shared": shared,
                "agreed": agreed,
                "agreement": agreed / shared,
                "kappa": (agreed * shared - chance) / denominator
                if denominator
                else None,
            }
        )
    return pairs


def _details(sql, key, case_id, identity, blind):
    body, label = sql(
        "SELECT r.result,l.human_ok FROM eval_results r LEFT JOIN eval_labels l "
        "ON l.run_id=r.run_id AND l.case_id=r.case_id WHERE r.run_id=? AND r.case_id=?",
        (key, case_id),
    ).fetchone()
    result = Result.model_validate_json(body)
    rows = sql(
        "SELECT reviewer,human_ok,comment,revision,updated_at FROM eval_reviews "
        "WHERE run_id=? AND case_id=? AND (?=0 OR reviewer=?) ORDER BY reviewer",
        (key, case_id, int(blind), identity),
    ).fetchall()
    # Render exact numbers as text, including integer IDs beyond JS precision.
    return {
        "id": case_id,
        "input": json.dumps(result.case.input, indent=2, ensure_ascii=False),
        "expected": json.dumps(result.case.expected, indent=2, ensure_ascii=False),
        "output": json.dumps(result.prediction.output, indent=2, ensure_ascii=False),
        "calls": len(result.prediction.calls),
        # Show evidence in the queue without loading a trace or its judge spans.
        "call_details": [
            {
                "name": call.name,
                "arguments": json.dumps(call.arguments, indent=2, ensure_ascii=False),
            }
            for call in result.prediction.calls
        ]
        if blind
        else [],
        "expected_calls": len(result.case.calls)
        if result.case.calls is not None
        else None,
        "match": result.case.match,
        **({} if blind else {"human_ok": None if label is None else bool(label)}),
        "reviews": [
            {
                **_author(author),
                "mine": author == identity,
                "human_ok": None if value is None else bool(value),
                "comment": comment,
                "revision": revision,
                "updated_at": updated,
            }
            for author, value, comment, revision, updated in rows
            if value is not None or comment or author == identity
        ],
    }


_QUEUE = """
WITH votes AS (
    SELECT case_id, COUNT(*) AS n, SUM(human_ok) AS correct,
           MAX(CASE WHEN reviewer=? THEN 1 ELSE 0 END) AS mine
    FROM eval_reviews WHERE run_id=? AND human_ok IS NOT NULL
    AND (?=0 OR reviewer=?) GROUP BY case_id
), queue AS (
    SELECT r.case_id,r.ordinal,COALESCE(v.correct,0) AS correct,
           COALESCE(v.n-v.correct,0) AS incorrect,COALESCE(v.mine,0) AS mine
    FROM eval_results r LEFT JOIN votes v ON v.case_id=r.case_id
    WHERE r.run_id=? AND r.model_error=0
)
"""
_FILTERS = {
    "all": "1=1",
    "unreviewed": "correct+incorrect=0",
    "pending": "mine=0",
    "disagreements": "correct>0 AND incorrect>0",
}


@router.get("/{key}")
def queue(
    request: Request,
    response: Response,
    key: Key,
    reviewer: Alias | None = None,
    blind: bool = False,
    filter: Literal["all", "unreviewed", "pending", "disagreements"] = "all",
    offset: int = Query(0, ge=0),
    limit: int = Query(25, ge=1, le=100),
    q: str = Query("", max_length=96, pattern=r"^[^\x00]*$"),
    focus: Key | None = None,
):
    response.headers["Cache-Control"] = "no-store"
    identity = _identity(request, reviewer)
    if blind and filter not in {"all", "pending"}:
        raise ValueError("This filter requires seeing other reviewers' votes.")
    if filter == "pending" and identity is None:
        raise ValueError("Choose a reviewer to view your pending cases.")
    store = _store(request)
    with store.session() as sql:
        # Older runs may need indexing before opening the read snapshot.
        _, header = pages.read_header(sql, key)
    with store.session() as sql:
        sql("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ" if store.dsn else "BEGIN")
        args = (identity, key, int(blind), identity, key)
        eligible, reviewed, mine, overlap, split = sql(
            _QUEUE + "SELECT COUNT(*),COUNT(CASE WHEN correct+incorrect>0 THEN 1 END),"
            "COUNT(CASE WHEN mine=1 THEN 1 END),COUNT(CASE WHEN correct+incorrect>=2 THEN 1 END),"
            "COUNT(CASE WHEN correct>0 AND incorrect>0 THEN 1 END) FROM queue",
            args,
        ).fetchone()
        where = " FROM queue WHERE " + _FILTERS[filter]
        search = ()
        if q:
            term = q.lower().replace("!", "!!").replace("_", "!_").replace("%", "!%")
            where += " AND LOWER(case_id) LIKE ? ESCAPE '!'"
            search = ("%" + term + "%",)
        matched, position = sql(
            _QUEUE + "SELECT COUNT(*),MAX(CASE WHEN case_id=? THEN pos END) "
            "FROM (SELECT case_id,ROW_NUMBER() OVER (ORDER BY ordinal)-1 AS pos"
            + where
            + ") AS filtered",
            (*args, focus, *search),
        ).fetchone()
        if position is not None:
            offset = position // limit * limit
        elif offset >= matched:
            offset = max(0, matched - 1) // limit * limit
        rows = sql(
            _QUEUE
            + "SELECT case_id,correct,incorrect,mine"
            + where
            + " ORDER BY ordinal LIMIT ? OFFSET ?",
            (*args, *search, limit, offset),
        ).fetchall()
        selected = focus if position is not None else rows[0][0] if rows else None
        response_data = {
            "reviewer": _author(identity) if identity else None,
            "counts": {
                "eligible": eligible,
                "excluded": header["total"] - eligible,
                "reviewed": reviewed,
                "mine": mine if identity else None,
                "overlap": overlap,
                "unanimous": overlap - split,
                "disagreements": split,
            },
            "pairs": [] if blind else _agreement(sql, key),
            "matched": matched,
            "offset": offset,
            "limit": limit,
            "items": [
                {"id": case, "correct": yes, "incorrect": no, "mine": bool(voted)}
                for case, yes, no, voted in rows
            ],
            "selected": _details(sql, key, selected, identity, blind)
            if selected
            else None,
        }
        if blind:
            response_data["counts"] = {
                field: response_data["counts"][field]
                for field in ("eligible", "excluded", "mine")
            }
            response_data["items"] = [
                {"id": row[0], "mine": bool(row[3])} for row in rows
            ]
            response_data["blind"] = True
        return response_data


@contextmanager
def _case_write(store, key, case_id):
    # Lock the same case for edits and publication, including the first vote.
    with store.session() as sql:
        if not store.dsn:
            sql("BEGIN IMMEDIATE")
        pages.read_header(sql, key)
        row = sql(
            "SELECT model_error FROM eval_results WHERE run_id=? AND case_id=?"
            + (" FOR UPDATE" if store.dsn else ""),
            (key, case_id),
        ).fetchone()
        if row is None:
            raise LookupError("case not found")
        if row[0]:
            raise ValueError("cannot review a failed prediction")
        yield sql


@router.put("/{key}/{case_id}")
def review(request: Request, key: Key, case_id: Key, payload: Decision):
    identity = _identity(request, payload.reviewer)
    if not identity:
        raise ValueError("Enter a reviewer alias.")
    with _case_write(_store(request), key, case_id) as sql:
        author = (key, case_id, identity)
        previous = sql(
            "SELECT revision FROM eval_reviews WHERE run_id=? AND case_id=? AND reviewer=?",
            author,
        ).fetchone()
        if payload.revision != (previous[0] if previous else 0):
            raise HTTPException(
                409, "Your review changed elsewhere. Refresh before editing."
            )
        if not previous and payload.human_ok is None and not payload.comment:
            raise ValueError("Choose a label or enter a comment.")
        value = None if payload.human_ok is None else int(payload.human_ok)
        updated = datetime.now(UTC).isoformat()
        # Keep a version even after a withdrawal so a stale tab cannot restore it.
        sql(
            "INSERT INTO eval_reviews VALUES (?,?,?,?,?,?,?) "
            "ON CONFLICT(run_id,case_id,reviewer) DO UPDATE SET "
            "human_ok=excluded.human_ok,comment=excluded.comment,"
            "revision=excluded.revision,updated_at=excluded.updated_at",
            (*author, value, payload.comment, payload.revision + 1, updated),
        )
        return {"revision": payload.revision + 1, "updated_at": updated}


@router.post("/{key}/{case_id}/publish")
def publish(request: Request, key: Key, case_id: Key, payload: Publication):
    store = _store(request)
    with _case_write(store, key, case_id) as sql:
        args = (key, case_id)
        yes, no = sql(
            "SELECT COALESCE(SUM(human_ok),0),COALESCE(SUM(1-human_ok),0) "
            "FROM eval_reviews WHERE run_id=? AND case_id=?",
            args,
        ).fetchone()
        if (yes, no) != (payload.correct, payload.incorrect):
            raise HTTPException(409, "The votes changed. Refresh before publishing.")
        if yes == no or max(yes, no) < 2:
            raise HTTPException(
                409, "A majority with at least two matching votes is required."
            )
        # The dashboard can edit a shared label independently of this queue.
        sql(
            "INSERT INTO eval_labels VALUES (?,?,NULL) ON CONFLICT(run_id,case_id) DO NOTHING",
            args,
        )
        current = sql(
            "SELECT human_ok FROM eval_labels WHERE run_id=? AND case_id=?"
            + (" FOR UPDATE" if store.dsn else ""),
            args,
        ).fetchone()[0]
        if current != payload.previous:
            raise HTTPException(
                409, "The shared label changed. Refresh before publishing."
            )
        sql(
            "UPDATE eval_labels SET human_ok=? WHERE run_id=? AND case_id=?",
            (int(yes > no), *args),
        )
        return {"human_ok": yes > no}
