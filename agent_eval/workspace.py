"""Local workspace, optional team sessions and project-level authorization."""

import json
import os
import re
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from threading import Lock
from time import monotonic
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import SecretStr, StringConstraints

from . import (
    assignments,
    evaluators,
    experiments,
    job_store,
    judge_history,
    quality,
    review,
)
from .models import Model
from .store import ROOT, Store

router = APIRouter(prefix="/api/workspace", tags=["Workspace"])
COOKIE = "eval_session"
SESSION_SECONDS = 12 * 60 * 60
USER = re.compile(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,47}")
TOKEN = re.compile(r"[!-~]{32,256}")


class Login(Model):
    user: str
    token: SecretStr


class Project(Model):
    name: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True, min_length=1, max_length=80, pattern=r"^[^\p{Cc}]+$"
        ),
    ]


class Membership(Model):
    role: Literal["admin", "editor", "reviewer", "viewer"]


@dataclass(frozen=True)
class Directory:
    owner: str
    users: dict[str, bytes]


@dataclass(frozen=True)
class Session:
    user: str
    fingerprint: bytes
    expires: float


def _unique(items):
    result = dict(items)
    if len(result) != len(items):
        raise ValueError
    return result


def _directory(path):
    data = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=_unique)
    if not isinstance(data, dict) or data.keys() != {"owner", "users"}:
        raise ValueError
    owner, users = data["owner"], data["users"]
    if not isinstance(users, dict) or not isinstance(owner, str) or owner not in users:
        raise ValueError
    fingerprints = {}
    for user, token in users.items():
        if not USER.fullmatch(user) or user == "local":
            raise ValueError
        if not isinstance(token, str) or not TOKEN.fullmatch(token):
            raise ValueError
        fingerprints[user] = sha256(token.encode()).digest()
    if len(set(fingerprints.values())) != len(users):
        raise ValueError
    return Directory(owner, fingerprints)


class Accounts:
    """Single-process, revocable sessions. The file is the only credential source."""

    def __init__(self):
        path = os.getenv("EVAL_USERS_FILE")
        self.path = Path(path) if path is not None else None
        self.sessions: dict[str, Session] = {}
        self.lock = Lock()

    def identify(self, cookie):
        if self.path is None:
            return None, None
        with self.lock:
            try:
                directory = _directory(self.path)
            except (OSError, ValueError, RecursionError):
                self.sessions.clear()
                raise HTTPException(
                    503, "Check EVAL_USERS_FILE on the server."
                ) from None
            now = monotonic()
            self.sessions = {
                key: item
                for key, item in self.sessions.items()
                if item.expires > now
                and directory.users.get(item.user) == item.fingerprint
            }
            session = self.sessions.get(cookie)
            return directory, session.user if session else None

    def sign_in(self, directory, payload, old):
        if directory is None:
            raise HTTPException(403, "Team sign-in is disabled.")
        token = payload.token.get_secret_value()
        digest = sha256(token.encode()).digest() if TOKEN.fullmatch(token) else None
        if not digest or not secrets.compare_digest(
            directory.users.get(payload.user, b""), digest
        ):
            raise HTTPException(401, "Invalid username or token.")
        key = secrets.token_urlsafe(32)
        with self.lock:
            self.sessions.pop(old, None)
            self.sessions[key] = Session(
                payload.user, digest, monotonic() + SESSION_SECONDS
            )
        return key

    def sign_out(self, cookie):
        with self.lock:
            self.sessions.pop(cookie, None)


def _record(sql, project, user, action, target):
    sql(
        "INSERT INTO eval_activity (project_id,stamp,actor,action,target) VALUES (?,?,?,?,?)",
        (project, datetime.now(UTC).isoformat(), user or "local", action, target),
    )


def _stop_review(sql, project, user):
    # Keep this with membership, even when the project's ballots use a separate DB.
    # Only assignments created after the interruption can use this account again.
    sql(
        "INSERT INTO eval_review_stops (project_id,username,stamp) VALUES (?,?,?) "
        "ON CONFLICT(project_id,username) DO UPDATE SET stamp=excluded.stamp",
        (project, user, datetime.now(UTC).isoformat()),
    )


def _prepare(store):
    evaluators.init(store)
    experiments.init(store)
    review.init(store)
    assignments.init(store)
    judge_history.init(store)
    quality.init(store)
    job_store.init(store)
    return store


def check_private_paths():
    """Prevent accidental disclosure through the unauthenticated static mount."""
    public = (ROOT / "web").resolve()
    for key in ("EVAL_USERS_FILE", "EVAL_RUNNERS_FILE", "EVAL_SQLITE"):
        value = os.getenv(key, "agent-eval.sqlite3" if key == "EVAL_SQLITE" else "")
        if value:
            path = Path(value)
            # SQLite sidecars and project files live next to the configured path.
            if path.resolve().is_relative_to(
                public
            ) or path.parent.resolve().is_relative_to(public):
                raise RuntimeError(f"Keep {key} outside the static web directory.")


class Workspace:
    def __init__(self, base: Store):
        self.accounts = Accounts()
        self.base = base
        self.lock = Lock()
        self.reviewer_accounts = None
        with base.session() as sql:
            sql(
                "CREATE TABLE IF NOT EXISTS eval_projects ("
                "id TEXT PRIMARY KEY, name TEXT NOT NULL, name_key TEXT NOT NULL UNIQUE)"
            )
            sql(
                "INSERT INTO eval_projects VALUES ('default','Default','default') "
                "ON CONFLICT(id) DO NOTHING"
            )
            sql(
                "CREATE TABLE IF NOT EXISTS eval_members ("
                "project_id TEXT REFERENCES eval_projects(id), username TEXT NOT NULL, "
                "role TEXT NOT NULL, PRIMARY KEY(project_id,username))"
            )
            sql(
                "CREATE TABLE IF NOT EXISTS eval_review_stops ("
                "project_id TEXT REFERENCES eval_projects(id), username TEXT NOT NULL, "
                "stamp TEXT NOT NULL, PRIMARY KEY(project_id,username))"
            )
            sql(
                "CREATE TABLE IF NOT EXISTS eval_activity ("
                "project_id TEXT REFERENCES eval_projects(id), stamp TEXT NOT NULL, "
                "actor TEXT NOT NULL, action TEXT NOT NULL, target TEXT NOT NULL)"
            )
            sql(
                "CREATE INDEX IF NOT EXISTS eval_activity_project "
                "ON eval_activity(project_id,stamp)"
            )
            rows = sql("SELECT id,name FROM eval_projects").fetchall()
        self.projects = {
            key: (name, _prepare(base if key == "default" else base.project(key)))
            for key, name in rows
        }

    def sync_reviewers(self, directory):
        if directory is None:
            return
        # A directory edit can remove an account or make it the workspace owner
        # without touching project membership. Record observed losses durably.
        eligible = frozenset(directory.users) - {directory.owner}
        if self.reviewer_accounts == eligible:
            return
        with self.lock:
            with self.base.session() as sql:
                for project, user in sql(
                    "SELECT project_id,username FROM eval_members WHERE role='reviewer'"
                ).fetchall():
                    if user not in eligible:
                        _stop_review(sql, project, user)
            self.reviewer_accounts = eligible

    def create(self, name, user):
        key = uuid4().hex
        with self.lock:
            with self.base.session() as sql:
                added = sql(
                    "INSERT INTO eval_projects VALUES (?,?,?) ON CONFLICT(name_key) DO NOTHING",
                    (key, name, name.casefold()),
                )
                if not added.rowcount:
                    raise HTTPException(409, "Project name already exists.")
                store = _prepare(self.base.project(key))
                _record(sql, key, user, "Created project", "Project")
            self.projects[key] = (name, store)
        return {"id": key, "name": name, "role": "admin"}

    def roles(self, directory, user):
        if directory is None or user == directory.owner:
            with self.lock:
                return dict.fromkeys(self.projects, "admin")
        if user is None:
            return {}
        with self.base.session() as sql:
            return dict(
                sql(
                    "SELECT project_id,role FROM eval_members WHERE username=?", (user,)
                )
            )

    def status(self, directory, user):
        projects = [
            {"id": key, "name": self.projects[key][0], "role": role}
            for key, role in self.roles(directory, user).items()
        ]
        projects.sort(
            key=lambda item: (item["id"] != "default", item["name"].casefold())
        )
        return {
            "team": directory is not None,
            "authenticated": directory is None or user is not None,
            "user": user,
            "can_create": directory is None or user == directory.owner,
            "projects": projects,
        }


async def browser_guard(request: Request, call_next):
    api = request.url.path.startswith("/api/")
    origin = f"{request.url.scheme}://{request.headers['host']}"
    if api and (
        request.headers.getlist("origin") not in ([], [origin])
        or request.headers.get("sec-fetch-site", "none") not in ("same-origin", "none")
    ):
        response = JSONResponse(
            {"detail": "Cross-origin request denied."}, status_code=403
        )
    else:
        response = await call_next(request)
    if api:
        response.headers["Cache-Control"] = "no-store"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
    return response


# Match the resolved endpoint, never a user-controlled URL prefix or query.
# Only fixed descriptions and system IDs belong in the project activity feed.
_ACTIONS = {
    "/api/datasets": ("Added dataset", "Dataset"),
    "/api/runs": ("Saved run", "Run"),
    "/api/runs/{key}/labels/{case_id}": ("Updated label", "Run"),
    "/api/runs/{key}/export-traces": ("Retried trace export", "Run"),
    "/api/review/{key}/{case_id}": ("Saved review", "Run"),
    "/api/review/{key}/{case_id}/publish": ("Published label", "Run"),
    # Do not publish the identity or activity of individual blind reviewers.
    "/api/assignments": ("Created blind assignment", "Assignment"),
    "/api/judge-history": ("Saved judge comparison", "Comparison"),
    "/api/judge-history/{key}": ("Deleted judge comparison", "Comparison"),
    "/api/jobs": ("Started job", "Job"),
    "/api/jobs/{key}/cancel": ("Requested cancellation", "Job"),
    "/api/jobs/{key}/retry": ("Retried job", "Job"),
    "/api/jobs/{key}/resume": ("Resumed job", "Job"),
    "/api/experiments": ("Saved experiment", "Experiment"),
    "/api/experiments/{key}/launch": ("Launched experiment", "Experiment"),
    "/api/experiments/{key}/rescore": ("Re-scored experiment", "Experiment"),
    "/api/evaluators": ("Saved evaluator", "Evaluator"),
    "/api/quality/policies": ("Saved quality policy", "Policy"),
}


def authorize(request: Request):
    workspace = request.app.state.workspace
    state = request.state
    state.directory, state.user = workspace.accounts.identify(
        request.cookies.get(COOKIE)
    )
    workspace.sync_reviewers(state.directory)
    endpoint = request.scope["endpoint"]
    if endpoint in {status, login}:
        yield
        return
    if request.headers.getlist("x-eval-user") not in ([], [state.user]):
        raise HTTPException(401, "Account changed. Reload this tab.")
    if endpoint is logout:
        yield
        return
    if state.directory and state.user is None:
        raise HTTPException(401, "Sign in to access the workspace.")
    if endpoint is create_project:
        if state.directory and state.user != state.directory.owner:
            raise HTTPException(403, "Only the workspace owner can create projects.")
        yield
        return

    selected = request.headers.getlist("x-eval-project") or ["default"]
    roles = workspace.roles(state.directory, state.user)
    if len(selected) != 1 or selected[0] not in roles:
        raise HTTPException(403, "No access to this project.")
    key = selected[0]
    state.role = roles[key]
    name, store = workspace.projects[key]
    state.store = request.app.state.store if key == "default" else store
    state.project = {"id": key, "name": name, "role": state.role}
    # Default deny, even for GET and read-only POSTs. New reporting routes
    # must never implicitly give a reviewer the answer key or a score proxy.
    if state.role == "reviewer":
        if endpoint not in request.app.state.reviewer_endpoints:
            raise HTTPException(
                403, "Blind reviewers can only access their assignments."
            )
        yield
        return
    if endpoint in {members, assign, remove} and state.role != "admin":
        raise HTTPException(403, "Project admin access required.")
    if endpoint in {assignments.validation, assignments.judge} and state.role not in {
        "editor",
        "admin",
    }:
        raise HTTPException(403, "Only organizers can access assignment results.")
    if endpoint is assignments.listing and state.role == "viewer":
        raise HTTPException(403, "Reviewer or organizer access required.")
    if (
        endpoint in {assignments.queue, assignments.vote}
        and state.directory
        and state.role != "reviewer"
    ):
        raise HTTPException(403, "Only project reviewers can open a personal ballot.")
    write = request.method != "GET" and endpoint is not quality.check_policy
    if write and state.role not in {"editor", "admin"}:
        raise HTTPException(403, "This action is unavailable for your project role.")
    yield
    path = request.scope["route"].path
    if write and path in _ACTIONS:
        action, target = _ACTIONS[path]
        resource = request.path_params.get("key", "")
        if re.fullmatch("[0-9a-f]{32}", resource):
            target += " " + resource
        with workspace.base.session() as sql:
            _record(sql, key, state.user, action, target)


@router.get("")
def status(request: Request):
    return request.app.state.workspace.status(
        request.state.directory, request.state.user
    )


@router.post("/login")
def login(request: Request, response: Response, payload: Login):
    workspace = request.app.state.workspace
    directory = request.state.directory
    key = workspace.accounts.sign_in(directory, payload, request.cookies.get(COOKIE))
    response.set_cookie(
        COOKIE,
        key,
        path="/api",
        max_age=SESSION_SECONDS,
        httponly=True,
        secure=request.url.scheme == "https",
        samesite="strict",
    )
    return workspace.status(directory, payload.user)


@router.post("/logout")
def logout(request: Request, response: Response):
    workspace = request.app.state.workspace
    workspace.accounts.sign_out(request.cookies.get(COOKIE))
    response.delete_cookie(COOKIE, path="/api", httponly=True, samesite="strict")
    return workspace.status(request.state.directory, None)


@router.post("/projects", status_code=201)
def create_project(request: Request, payload: Project):
    return request.app.state.workspace.create(payload.name, request.state.user)


@router.get("/members")
def members(request: Request):
    directory = request.state.directory
    if not directory:
        return {"members": [], "users": []}
    with request.app.state.workspace.base.session() as sql:
        roles = dict(
            sql(
                "SELECT username,role FROM eval_members WHERE project_id=?",
                (request.state.project["id"],),
            )
        )
    roles[directory.owner] = "admin"
    return {
        "members": [
            {"user": user, "role": role, "owner": user == directory.owner}
            for user, role in sorted(roles.items())
        ],
        "users": sorted(directory.users),
    }


def _change(request, user, role):
    directory = request.state.directory
    actor = request.state.user
    project = request.state.project["id"]
    if directory is None:
        raise HTTPException(403, "Configure EVAL_USERS_FILE to manage members.")
    if user in {directory.owner, actor}:
        raise HTTPException(403, "Cannot change the owner or your own membership.")
    workspace = request.app.state.workspace
    with workspace.lock, workspace.base.session() as sql:
        # A concurrent admin may have revoked access since the request started.
        if (
            actor != directory.owner
            and not sql(
                "SELECT 1 FROM eval_members WHERE project_id=? AND username=? AND role='admin'",
                (project, actor),
            ).fetchone()
        ):
            raise HTTPException(403, "Project admin access required.")
        previous = sql(
            "SELECT role FROM eval_members WHERE project_id=? AND username=?",
            (project, user),
        ).fetchone()
        if previous and previous[0] != role:
            _stop_review(sql, project, user)
        if role:
            if user not in directory.users:
                raise LookupError("Unknown account.")
            sql(
                "INSERT INTO eval_members VALUES (?,?,?) ON CONFLICT(project_id,username) "
                "DO UPDATE SET role=excluded.role",
                (project, user, role),
            )
            _record(sql, project, actor, "Assigned " + role, user)
        else:
            removed = sql(
                "DELETE FROM eval_members WHERE project_id=? AND username=?",
                (project, user),
            )
            if not removed.rowcount:
                raise LookupError("Not a project member.")
            _record(sql, project, actor, "Removed member", user)
    return members(request)


@router.put("/members/{user}")
def assign(request: Request, user: str, payload: Membership):
    return _change(request, user, payload.role)


@router.delete("/members/{user}")
def remove(request: Request, user: str):
    return _change(request, user, None)


@router.get("/activity")
def activity(request: Request, limit: int = Query(50, ge=1, le=200)):
    with request.app.state.workspace.base.session() as sql:
        rows = sql(
            "SELECT stamp,actor,action,target FROM eval_activity "
            "WHERE project_id=? ORDER BY stamp DESC LIMIT ?",
            (request.state.project["id"], limit),
        ).fetchall()
    return [
        {"at": stamp, "user": actor, "action": action, "target": target}
        for stamp, actor, action, target in rows
    ]
