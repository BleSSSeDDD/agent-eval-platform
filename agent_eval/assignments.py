"""Fixed, independent ballots for judge validation, separate from shared run labels."""

import json
from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import Field

from .blind import ReviewInstructions, make_kit
from .models import Key, Model
from .review import Alias

router = APIRouter(prefix="/api/assignments", tags=["Blind assignments"])


class Assignment(ReviewInstructions):
    run_id: Key
    reviewers: list[Alias] = Field(min_length=2, max_length=2)
    arbiter: Alias


class Vote(Model):
    reviewer: Alias | None = None
    vote: Literal["yes", "no", "unknown"]


def init(store):
    with store.session() as sql:
        sql(
            "CREATE TABLE IF NOT EXISTS eval_assignments ("
            "id TEXT PRIMARY KEY, team INTEGER NOT NULL, created_at TEXT NOT NULL, "
            "run_id TEXT NOT NULL REFERENCES eval_runs(id), guidance TEXT NOT NULL, "
            "reviewer_a TEXT NOT NULL, reviewer_b TEXT NOT NULL, arbiter TEXT NOT NULL, "
            "excluded INTEGER NOT NULL, organizer TEXT NOT NULL)"
        )
        sql(
            "CREATE TABLE IF NOT EXISTS eval_assignment_cards ("
            "assignment_id TEXT NOT NULL REFERENCES eval_assignments(id), "
            "code TEXT NOT NULL, evidence TEXT NOT NULL, "
            "vote_a TEXT, vote_b TEXT, vote_c TEXT, PRIMARY KEY(assignment_id,code))"
        )


def _team(request):
    # Never allow local aliases to claim authenticated ballots, or vice versa.
    return int(request.state.directory is not None)


def _candidates(request):
    directory = request.state.directory
    if directory is None or request.state.role == "reviewer":
        return []
    with request.app.state.workspace.base.session() as sql:
        rows = sql(
            "SELECT username FROM eval_members WHERE project_id=? AND role='reviewer' "
            "ORDER BY username",
            (request.state.project["id"],),
        ).fetchall()
    return [
        user for (user,) in rows if user in directory.users and user != directory.owner
    ]


# The same rule controls the arbiter's read, write and progress. Neither an
# abstention nor a missing vote constitutes a disagreement.
_DISPUTE = "((vote_a='yes' AND vote_b='no') OR (vote_a='no' AND vote_b='yes'))"
_COLUMNS = ("vote_a", "vote_b", "vote_c")


def _progress(name, slot, done, total):
    return {
        "reviewer": name,
        "role": "arbiter" if slot == 2 else "reviewer",
        "done": done,
        "total": total,
    }


def _summaries(request, sql, key=None):
    where = "a.team=?"
    args = [_team(request)]
    if key is not None:
        where += " AND a.id=?"
        args.append(key)
    personal = request.state.role == "reviewer"
    if personal:
        where += " AND ? IN (a.reviewer_a,a.reviewer_b,a.arbiter)"
        args.append(request.state.user)
    rows = sql(
        "SELECT a.id,a.created_at,a.run_id,a.guidance,a.excluded,"
        "a.reviewer_a,a.reviewer_b,a.arbiter,COUNT(*),"
        "COUNT(vote_a),COUNT(vote_b),COUNT(vote_c),"
        f"COUNT(CASE WHEN {_DISPUTE} THEN 1 END),"
        "COUNT(CASE WHEN vote_c IN ('yes','no') THEN 1 END) "
        "FROM eval_assignments a JOIN eval_assignment_cards c ON a.id=c.assignment_id "
        f"WHERE {where} GROUP BY a.id ORDER BY a.created_at DESC,a.id",
        tuple(args),
    )
    result = []
    for row in rows:
        identity, created, run, guidance, excluded, first, second, arbiter = row[:8]
        total, done_a, done_b, done_c, disputes, resolved = row[8:]
        progress = [
            _progress(first, 0, done_a, total),
            _progress(second, 1, done_b, total),
            _progress(arbiter, 2, done_c, disputes),
        ]
        item = {
            "id": identity,
            "created_at": created,
            "guidance": guidance,
            "total": total,
            "mine": None,
        }
        if personal:
            item["mine"] = next(
                p for p in progress if p["reviewer"] == request.state.user
            )
        else:
            item.update(
                run_id=run,
                excluded=excluded,
                progress=progress,
                disputes=disputes,
                resolved=resolved,
            )
        result.append(item)
    return result


@router.get("")
def listing(request: Request):
    with request.state.store.session() as sql:
        items = _summaries(request, sql)
    return {
        "team": bool(_team(request)),
        "candidates": _candidates(request),
        "assignments": items,
    }


@router.post("", status_code=201)
def create(request: Request, payload: Assignment):
    people = [*payload.reviewers, payload.arbiter]
    if len({name.casefold() for name in people}) != 3:
        raise ValueError("Choose two different reviewers and a separate arbiter.")
    if _team(request) and not set(people).issubset(_candidates(request)):
        raise ValueError("Choose three active project members with the reviewer role.")
    if "\x00" in payload.guidance:
        raise ValueError("Remove the null character from the instructions.")
    store = request.state.store
    deck, organizer = make_kit(store.report(payload.run_id), payload.guidance)
    key = deck["version"]
    with store.session() as sql:
        sql(
            "INSERT INTO eval_assignments "
            "(id,team,created_at,run_id,guidance,reviewer_a,reviewer_b,arbiter,excluded,organizer) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                key,
                _team(request),
                datetime.now(UTC).isoformat(),
                payload.run_id,
                deck["guidance"],
                *people,
                organizer["excluded"],
                json.dumps(organizer, ensure_ascii=False),
            ),
        )
        for card in deck["cards"]:
            sql(
                "INSERT INTO eval_assignment_cards (assignment_id,code,evidence) VALUES (?,?,?)",
                (key, card["key"], json.dumps(card, ensure_ascii=False)),
            )
        return _summaries(request, sql, key)[0]


def _participant(request, sql, key, alias):
    user = request.state.user
    if user and alias is not None and alias != user:
        raise HTTPException(403, "Use your signed-in reviewer identity.")
    name = user or alias
    if not name:
        raise ValueError("Choose a local reviewer alias.")
    row = sql(
        "SELECT reviewer_a,reviewer_b,arbiter,guidance FROM eval_assignments "
        "WHERE id=? AND team=?",
        (key, _team(request)),
    ).fetchone()
    if not row or name not in row[:3]:
        raise LookupError("Assignment not found for this reviewer.")
    slot = row[:3].index(name)
    condition = " AND " + _DISPUTE if slot == 2 else ""
    return name, slot, row[3], condition


@router.get("/{key}/queue")
def queue(request: Request, key: Key, reviewer: Alias | None = None):
    with request.state.store.session() as sql:
        name, slot, guidance, condition = _participant(request, sql, key, reviewer)
        rows = sql(
            f"SELECT evidence,{_COLUMNS[slot]} FROM eval_assignment_cards "
            f"WHERE assignment_id=?{condition} ORDER BY LENGTH(code),code",
            (key,),
        )
        cards = [{**json.loads(body), "vote": value} for body, value in rows]
    done = sum(card["vote"] is not None for card in cards)
    return {
        "id": key,
        "guidance": guidance,
        **_progress(name, slot, done, len(cards)),
        "cards": cards,
    }


@router.put("/{key}/votes/{card}")
def vote(request: Request, key: Key, card: Key, payload: Vote):
    with request.state.store.session() as sql:
        _, slot, _, condition = _participant(request, sql, key, payload.reviewer)
        column = _COLUMNS[slot]
        # A single conditional update prevents lost votes on both backends.
        # The primary votes cannot change after a dispute becomes visible.
        changed = sql(
            f"UPDATE eval_assignment_cards SET {column}=? "
            f"WHERE assignment_id=? AND code=? AND {column} IS NULL{condition}",
            (payload.vote, key, card),
        )
        if not changed.rowcount:
            if not sql(
                "SELECT 1 FROM eval_assignment_cards "
                f"WHERE assignment_id=? AND code=?{condition}",
                (key, card),
            ).fetchone():
                raise LookupError("Card not in this queue.")
            raise HTTPException(409, "Vote already recorded. Reload your queue.")
    return {"key": card, "vote": payload.vote}


def _organizer(request, sql, key):
    row = sql(
        "SELECT organizer,guidance FROM eval_assignments WHERE id=? AND team=?",
        (key, _team(request)),
    ).fetchone()
    if not row:
        raise LookupError("Assignment not found.")
    return json.loads(row[0]), row[1]


@router.get("/{key}/validation")
def validation(request: Request, key: Key):
    with request.state.store.session() as sql:
        organizer, _ = _organizer(request, sql, key)
        rows = sql(
            "SELECT code,vote_a,vote_b,vote_c FROM eval_assignment_cards "
            "WHERE assignment_id=?",
            (key,),
        ).fetchall()

    def ballot(index):
        answers = {r[0]: {"answer": r[index]} for r in rows if r[index] is not None}
        if not answers:
            return None
        # Only opaque, distinct reviewer IDs are needed for validation.
        return {"version": key, "reviewer": str(index), "answers": answers}

    first, second = ballot(1), ballot(2)
    if first is None or second is None:
        raise HTTPException(409, "Both reviewers must submit at least one vote.")
    return {
        "organizer": organizer,
        "first": first,
        "second": second,
        "third": ballot(3),
    }


@router.get("/{key}/judges/{run_id}")
def judge(request: Request, key: Key, run_id: Key):
    store = request.state.store
    with store.session() as sql:
        organizer, guidance = _organizer(request, sql, key)
    _, candidate = make_kit(store.report(run_id), guidance)
    if candidate["assignment"] != organizer["assignment"]:
        raise HTTPException(409, "Compare runs on the same recorded cases and answers.")
    return candidate
