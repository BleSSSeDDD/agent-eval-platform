"""Fixed, independent ballots for judge validation, separate from shared run labels."""

import json
from collections import defaultdict
from contextlib import contextmanager, nullcontext
from datetime import UTC, datetime
from time import time_ns
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import Field

from .blind import ReviewInstructions, make_kit
from .models import Key, Model
from .review import Alias, Count

router = APIRouter(prefix="/api/assignments", tags=["Blind assignments"])


class Assignment(ReviewInstructions):
    run_id: Key
    reviewers: list[Alias] = Field(min_length=2, max_length=2)
    arbiter: Alias


class Vote(Model):
    reviewer: Alias | None = None
    vote: Literal["yes", "no", "unknown"]


class Replacement(Model):
    reviewer: Alias
    replacement: Alias


_COLUMNS = ("vote_a", "vote_b", "vote_c")
_PEOPLE = ("reviewer_a", "reviewer_b", "arbiter")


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
        # Cards hold the current votes. The append-only log stores authors and
        # the order of changes. An empty card code marks a departing reviewer.
        sql(
            "CREATE TABLE IF NOT EXISTS eval_assignment_events ("
            "assignment_id TEXT NOT NULL REFERENCES eval_assignments(id), "
            "revision INTEGER NOT NULL, updated BIGINT, slot INTEGER NOT NULL, "
            "reviewer TEXT NOT NULL, code TEXT NOT NULL, vote TEXT, "
            "PRIMARY KEY(assignment_id,revision,slot,code))"
        )
        sql(
            "CREATE INDEX IF NOT EXISTS eval_assignment_authors "
            "ON eval_assignment_events(assignment_id,slot,reviewer,code)"
        )
        # Legacy votes form one baseline. No historical order or timestamp is known.
        if not sql("SELECT 1 FROM eval_assignment_events LIMIT 1").fetchone():
            for slot, (person, column) in enumerate(zip(_PEOPLE, _COLUMNS)):
                sql(
                    "INSERT INTO eval_assignment_events "
                    f"SELECT assignment_id,0,NULL,?,{person},code,{column} "
                    "FROM eval_assignment_cards JOIN eval_assignments ON assignment_id=id "
                    f"WHERE {column} IS NOT NULL",
                    (slot,),
                )


def _team(request):
    # Never allow local aliases to claim authenticated ballots, or vice versa.
    return int(request.state.directory is not None)


def _roster(request):
    directory = request.state.directory
    if directory is None:
        return {}
    workspace = request.app.state.workspace
    with workspace.base.session() as sql:
        rows = sql(
            "SELECT username,stamp FROM eval_members LEFT JOIN eval_review_stops "
            "USING(project_id,username) WHERE project_id=? AND role='reviewer' "
            "ORDER BY username",
            (request.state.project["id"],),
        ).fetchall()
    return {
        user: stamp
        for user, stamp in rows
        if user in directory.users and user in workspace.reviewer_accounts
    }


def _eligible(roster, name, created):
    return name in roster and (not roster[name] or roster[name] < created)


def _lock(sql, key, team):
    # Serialize votes, replacements and history saves on both databases. The
    # first write starts SQLite's transaction and locks the row in PostgreSQL.
    if not sql(
        "UPDATE eval_assignments SET id=id WHERE id=? AND team=?", (key, team)
    ).rowcount:
        raise LookupError("Assignment not found.")


@contextmanager
def _session(request, *, write=False, key=None):
    store = request.state.store
    workspace = request.app.state.workspace
    # Membership can live in a different database. Coordinate with _change
    # until the project's write has committed, including assignment creation.
    with workspace.lock if write and _team(request) else nullcontext():
        roster = _roster(request)
        with store.session() as sql:
            if not write:
                _snapshot(sql, store)
            elif key:
                _lock(sql, key, _team(request))
            yield sql, roster


def _snapshot(sql, store):
    sql("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ" if store.dsn else "BEGIN")


def _record(sql, key, slot, name, code="", vote=None):
    revision, updated = sql(
        "SELECT revision,updated FROM eval_assignment_events "
        "WHERE assignment_id=? ORDER BY revision DESC LIMIT 1",
        (key,),
    ).fetchone() or (0, None)
    stamp = max(updated or 0, time_ns() // 1_000_000)
    sql(
        "INSERT INTO eval_assignment_events VALUES (?,?,?,?,?,?,?)",
        (key, revision + 1, stamp, slot, name, code, vote),
    )


# The same rule controls the arbiter's read, write and progress. Neither an
# abstention nor a missing vote constitutes a disagreement.
_DISPUTE = "((vote_a='yes' AND vote_b='no') OR (vote_a='no' AND vote_b='yes'))"


def _state(revision, updated, total, first, second, disputes, resolved):
    final = first == second == total and disputes == resolved
    return {
        "revision": revision,
        "updated": updated,
        "status": "final" if final else "draft",
    }


def _progress(name, slot, done, total):
    return {
        "reviewer": name,
        "role": "arbiter" if slot == 2 else "reviewer",
        "done": done,
        "total": total,
    }


def _rows(sql, team, key=None, user=None):
    where = "a.team=?"
    args = [team]
    if key is not None:
        where += " AND a.id=?"
        args.append(key)
    if user:
        where += " AND ? IN (a.reviewer_a,a.reviewer_b,a.arbiter)"
        args.append(user)
    rows = sql(
        "SELECT a.id,a.created_at,a.run_id,a.guidance,a.excluded,"
        "a.reviewer_a,a.reviewer_b,a.arbiter,COUNT(*),"
        "COUNT(vote_a),COUNT(vote_b),COUNT(vote_c),"
        f"COUNT(CASE WHEN {_DISPUTE} THEN 1 END),"
        "COUNT(CASE WHEN vote_c IN ('yes','no') THEN 1 END),"
        "(SELECT revision FROM eval_assignment_events WHERE assignment_id=a.id "
        "ORDER BY revision DESC LIMIT 1),"
        "(SELECT updated FROM eval_assignment_events WHERE assignment_id=a.id "
        "ORDER BY revision DESC LIMIT 1) "
        "FROM eval_assignments a JOIN eval_assignment_cards c ON a.id=c.assignment_id "
        f"WHERE {where} GROUP BY a.id ORDER BY a.created_at DESC,a.id",
        tuple(args),
    )
    for row in rows:
        identity, created, run, guidance, excluded, first, second, arbiter = row[:8]
        total, done_a, done_b, done_c, disputes, resolved, revision, updated = row[8:]
        if revision is None:
            revision = 0
            updated = int(datetime.fromisoformat(created).timestamp() * 1000)
        yield {
            "id": identity,
            "created_at": created,
            "guidance": guidance,
            "total": total,
            "mine": None,
            "run_id": run,
            "excluded": excluded,
            "progress": [
                _progress(first, 0, done_a, total),
                _progress(second, 1, done_b, total),
                _progress(arbiter, 2, done_c, disputes),
            ],
            "disputes": disputes,
            "resolved": resolved,
            **_state(revision, updated, total, done_a, done_b, disputes, resolved),
        }


def annotation_state(sql, key, team):
    """Read the current annotation under the same lock as the history insert."""
    _lock(sql, key, team)
    item = next(_rows(sql, team, key))
    if not all(p["done"] for p in item["progress"][:2]):
        raise HTTPException(412, "Both reviewers must submit at least one vote.")
    return {name: item[name] for name in ("revision", "status", "updated")}


def _previous(sql, key):
    # Each departing participant has one marker plus their original votes.
    rows = sql(
        "SELECT assignment_id,slot,reviewer,COUNT(*)-1,"
        "COUNT(CASE WHEN slot=2 AND vote='unknown' THEN 1 END) "
        "FROM eval_assignment_events "
        + ("WHERE assignment_id=? " if key else "")
        + "GROUP BY assignment_id,slot,reviewer HAVING MIN(code)='' "
        "ORDER BY MAX(revision)",
        (key,) if key else (),
    )
    previous = defaultdict(list)
    for identity, slot, reviewer, done, reopened in rows:
        previous[identity, slot].append(
            {"reviewer": reviewer, "done": done, "reopened": reopened}
        )
    return previous


def _summaries(request, sql, roster, key=None):
    user = request.state.user if request.state.role == "reviewer" else None
    team = _team(request)
    previous = _previous(sql, key) if team else {}
    result = []
    for item in _rows(sql, team, key, user):
        created = item["created_at"]
        people = item["progress"]
        if user:
            if not _eligible(roster, user, created):
                continue
            slot = next(i for i, p in enumerate(people) if p["reviewer"] == user)
            mine = people[slot]
            prior = previous[item["id"], slot]
            hidden = sum(p["done"] - p["reopened"] for p in prior)
            mine["total"] -= hidden
            mine["done"] -= hidden
            result.append(
                {
                    "id": item["id"],
                    "guidance": item["guidance"],
                    "created_at": created,
                    "mine": mine,
                    "total": mine["total"],
                }
            )
            continue
        item["previous_reviewers"] = []
        item["blocked_reviewers"] = [
            name for name in roster if not _eligible(roster, name, created)
        ]
        pending = any(p["done"] < p["total"] for p in people[:2])
        for slot, person in enumerate(people):
            available = not team or _eligible(roster, person["reviewer"], created)
            remaining = person["done"] < person["total"] or (slot == 2 and pending)
            unsure = slot == 2 and person["done"] > item["resolved"]
            prior = previous.get((item["id"], slot), [])
            item["previous_reviewers"].extend(p["reviewer"] for p in prior)
            person.update(
                available=available,
                replaceable=bool(team and (unsure or (not available and remaining))),
                previous=prior,
            )
        result.append(item)
    return result


@router.get("")
def listing(request: Request):
    with _session(request) as (sql, roster):
        items = _summaries(request, sql, roster)
    return {
        "team": bool(_team(request)),
        "candidates": [] if request.state.role == "reviewer" else list(roster),
        "assignments": items,
    }


@router.post("", status_code=201)
def create(request: Request, payload: Assignment):
    people = [*payload.reviewers, payload.arbiter]
    if len({name.casefold() for name in people}) != 3:
        raise ValueError("Choose two different reviewers and a separate arbiter.")
    if "\x00" in payload.guidance:
        raise ValueError("Remove the null character from the instructions.")
    store = request.state.store
    deck, organizer = make_kit(store.report(payload.run_id), payload.guidance)
    key = deck["version"]
    with _session(request, write=True) as (sql, roster):
        if _team(request) and not set(people).issubset(roster):
            raise ValueError(
                "Choose three active project members with the reviewer role."
            )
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
        return _summaries(request, sql, roster, key)[0]


@router.put("/{key}/replace")
def replace(request: Request, key: Key, payload: Replacement):
    if not _team(request):
        raise HTTPException(403, "Reassignment requires team accounts.")
    with _session(request, write=True, key=key) as (sql, roster):
        item = _summaries(request, sql, roster, key)[0]
        people = [person["reviewer"] for person in item["progress"]]
        if payload.reviewer not in people:
            raise HTTPException(409, "Assignment changed. Reload the assignment.")
        slot = people.index(payload.reviewer)
        if not item["progress"][slot]["replaceable"]:
            raise HTTPException(409, "This participant has no work to reassign.")
        used = {name.casefold() for name in people + item["previous_reviewers"]}
        if payload.replacement.casefold() in used or not _eligible(
            roster, payload.replacement, item["created_at"]
        ):
            raise ValueError("Choose a new eligible project reviewer.")
        _record(sql, key, slot, payload.reviewer)
        sql(
            f"UPDATE eval_assignments SET {_PEOPLE[slot]}=? WHERE id=?",
            (payload.replacement, key),
        )
        if slot == 2:
            # Abstentions remain in the previous revision. A fresh arbiter only
            # sees open disputes and never learns the previous arbiter's votes.
            sql(
                "UPDATE eval_assignment_cards SET vote_c=NULL "
                "WHERE assignment_id=? AND vote_c='unknown'",
                (key,),
            )
        return _summaries(request, sql, roster, key)[0]


def _participant(request, sql, roster, key, alias):
    user = request.state.user
    if user and alias is not None and alias != user:
        raise HTTPException(403, "Use your signed-in reviewer identity.")
    name = user or alias
    if not name:
        raise ValueError("Choose a local reviewer alias.")
    row = sql(
        "SELECT reviewer_a,reviewer_b,arbiter,guidance,created_at FROM eval_assignments "
        "WHERE id=? AND team=?",
        (key, _team(request)),
    ).fetchone()
    if not row or name not in row[:3] or (user and not _eligible(roster, name, row[4])):
        raise LookupError("Assignment not found for this reviewer.")
    slot = row[:3].index(name)
    condition = " AND " + _DISPUTE if slot == 2 else ""
    condition += (
        f" AND ({_COLUMNS[slot]} IS NULL OR EXISTS (SELECT 1 FROM eval_assignment_events e "
        "WHERE e.assignment_id=eval_assignment_cards.assignment_id "
        "AND e.code=eval_assignment_cards.code AND e.slot=? AND e.reviewer=?))"
    )
    return name, slot, row[3], condition


@router.get("/{key}/queue")
def queue(request: Request, key: Key, reviewer: Alias | None = None):
    with _session(request) as (sql, roster):
        name, slot, guidance, condition = _participant(
            request, sql, roster, key, reviewer
        )
        rows = sql(
            f"SELECT evidence,{_COLUMNS[slot]} FROM eval_assignment_cards "
            f"WHERE assignment_id=?{condition} ORDER BY LENGTH(code),code",
            (key, slot, name),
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
    with _session(request, write=True, key=key) as (sql, roster):
        name, slot, _, condition = _participant(
            request, sql, roster, key, payload.reviewer
        )
        column = _COLUMNS[slot]
        # A single conditional update prevents lost votes on both backends.
        # The primary votes cannot change after a dispute becomes visible.
        changed = sql(
            f"UPDATE eval_assignment_cards SET {column}=? "
            f"WHERE assignment_id=? AND code=? AND {column} IS NULL{condition}",
            (payload.vote, key, card, slot, name),
        )
        if not changed.rowcount:
            if not sql(
                "SELECT 1 FROM eval_assignment_cards "
                f"WHERE assignment_id=? AND code=?{condition}",
                (key, card, slot, name),
            ).fetchone():
                raise LookupError("Card not in this queue.")
            raise HTTPException(409, "Vote already recorded. Reload your queue.")
        _record(sql, key, slot, name, card, payload.vote)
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
def validation(request: Request, key: Key, revision: Count | None = None):
    with request.state.store.session() as sql:
        _snapshot(sql, request.state.store)
        organizer, _ = _organizer(request, sql, key)
        rows = sql(
            "SELECT revision,updated,slot,code,vote FROM eval_assignment_events "
            "WHERE assignment_id=? ORDER BY revision",
            (key,),
        ).fetchall()
    latest = rows[-1][0] if rows else 0
    if revision is None:
        revision = latest
    if revision > latest:
        raise LookupError("Annotation revision not found.")
    votes = [{}, {}, {}]
    ready = set()
    revisions = []
    updated = None
    for number, stamp, slot, code, value in rows:
        if code and slot < 2:
            ready.add(slot)
        if len(ready) == 2 and (not revisions or number != revisions[-1]):
            revisions.append(number)
        if number > revision:
            continue
        updated = stamp
        if code:
            votes[slot][code] = value
        elif slot == 2:
            votes[2] = {k: v for k, v in votes[2].items() if v != "unknown"}
    first, second, third = votes
    if not first or not second:
        raise HTTPException(409, "Both reviewers must submit at least one vote.")
    disputes = sum(
        {first[code], second[code]} == {"yes", "no"}
        for code in first.keys() & second.keys()
    )
    resolved = sum(value != "unknown" for value in third.values())
    state = _state(
        revision,
        updated,
        len(organizer["items"]),
        len(first),
        len(second),
        disputes,
        resolved,
    )

    def ballot(index):
        answers = {code: {"answer": value} for code, value in votes[index - 1].items()}
        if not answers:
            return None
        # Only opaque, distinct reviewer IDs are needed for validation.
        return {"version": key, "reviewer": str(index), "answers": answers}

    return {
        **state,
        "latest": latest,
        "revisions": revisions,
        "organizer": organizer,
        "first": ballot(1),
        "second": ballot(2),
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
