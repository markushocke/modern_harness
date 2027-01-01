"""Durable server-side project admission and generation fencing.

The service runs a single API process, as does the existing Knowledge writer.
All scoped requests hold a lease for the complete HTTP operation. Reset
revokes first, then refuses cleanup until in-flight leases have drained.
"""
from contextlib import closing, contextmanager
import hashlib
import json
import hmac
import re
import secrets
import shutil
import sqlite3
import time
from collections import Counter
from threading import RLock
from uuid import UUID, uuid4
import anyio
import logging

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from .project_namespace import (ProjectGeneration, ProjectGrant, StorageScope,
                                storage_scope, project_storage_root)
from .contracts import PUBLIC_RESEARCH_ID

TOKEN = re.compile(r"mh-project-[A-Za-z0-9_-]{43}")
SESSION_TTL = 24 * 3600
VIEWER_TTL = 15 * 60
LOCK = RLock()
ACTIVE = Counter()
LEGACY = "legacy"


def hashed(token):
    return hashlib.sha256(token.encode()).hexdigest()


@contextmanager
def database():
    folder = project_storage_root()
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    with closing(sqlite3.connect(folder / "registry.db", timeout=15)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS projects (
            id TEXT PRIMARY KEY, generation INTEGER NOT NULL,
            state TEXT NOT NULL CHECK(state IN ('active','resetting','deleted')))""")
        db.execute("""CREATE TABLE IF NOT EXISTS grants (
            digest TEXT PRIMARY KEY, project TEXT NOT NULL, generation INTEGER NOT NULL,
            session TEXT NOT NULL, expires REAL NOT NULL, grant TEXT NOT NULL)""")
        db.execute("""CREATE TABLE IF NOT EXISTS viewers (
            digest TEXT PRIMARY KEY, project TEXT NOT NULL, generation INTEGER NOT NULL,
            expires REAL NOT NULL, grant TEXT NOT NULL)""")
        db.execute("""CREATE TABLE IF NOT EXISTS grant_policy (
            project TEXT NOT NULL, generation INTEGER NOT NULL, policy TEXT NOT NULL,
            PRIMARY KEY(project,generation))""")
        db.execute("""CREATE TABLE IF NOT EXISTS reset_intents (
            project TEXT NOT NULL, generation INTEGER NOT NULL, action TEXT NOT NULL,
            PRIMARY KEY(project,generation))""")
        db.execute("""CREATE TABLE IF NOT EXISTS legacy_gate (
            id INTEGER PRIMARY KEY CHECK(id=1), state TEXT NOT NULL CHECK(state IN ('open','frozen','retired')),
            backup TEXT)""")
        db.execute("INSERT OR IGNORE INTO legacy_gate VALUES(1,'open',NULL)")
        yield db


def require_admin(request, legacy_key, admin):
    value = request.headers.get("authorization", "")
    if len(admin) < 16 or hmac.compare_digest(admin, legacy_key) or not hmac.compare_digest(value, "Bearer " + admin):
        raise HTTPException(403, "Independent project administrator credential required")


def issue(grant, *, clock=time.time):
    project, gen = str(grant.project_id), grant.generation
    if grant.read_only or len(set(grant.repositories)) != len(grant.repositories) or PUBLIC_RESEARCH_ID in map(str, grant.repositories):
        raise HTTPException(400, "Invalid project repository grant")
    with LOCK, database() as db:
        row = db.execute("SELECT generation,state FROM projects WHERE id=?", (project,)).fetchone()
        if row is None:
            if gen != 1:
                raise HTTPException(409, "Unknown initial generation")
            db.execute("INSERT INTO projects VALUES (?,1,'active')", (project,))
        elif row != (gen, "active"):
            raise HTTPException(409, "Project generation is unavailable")
        policy = json.dumps([sorted(map(str, grant.repositories)), grant.public_research])
        existing = db.execute("SELECT policy FROM grant_policy WHERE project=? AND generation=?", (project, gen)).fetchone()
        if existing and existing[0] != policy:
            raise HTTPException(409, "Repository/public permissions changed; reset the project generation")
        db.execute("INSERT OR IGNORE INTO grant_policy VALUES(?,?,?)", (project, gen, policy))
        db.execute("DELETE FROM grants WHERE expires<=?", (clock(),))
        # One writer session per project. No silent takeover on restart.
        if db.execute("SELECT 1 FROM grants WHERE project=? LIMIT 1", (project,)).fetchone():
            raise HTTPException(409, "Project already has an active session; revoke it explicitly")
        token = "mh-project-" + secrets.token_urlsafe(32)
        db.execute("INSERT INTO grants VALUES(?,?,?,?,?,?)",
                   (hashed(token), project, gen, str(grant.session_id), clock()+SESSION_TTL, grant.model_dump_json()))
    return token


def issue_viewer(generation, *, clock=time.time):
    from uuid import uuid4
    pid, gen = str(generation.project_id), generation.generation
    with LOCK, database() as db:
        row = db.execute("""SELECT grant_policy.policy FROM grant_policy JOIN projects
            ON projects.id=grant_policy.project AND projects.generation=grant_policy.generation
            WHERE project=? AND grant_policy.generation=? AND projects.state='active'""", (pid, gen)).fetchone()
        if row is None:
            raise HTTPException(409, "Project generation must have been enrolled before inspection")
        repositories, public = json.loads(row[0])
        grant = ProjectGrant(**generation.model_dump(), session_id=uuid4(), repositories=repositories,
                             public_research=public, read_only=True, live_research=False,
                             deep_research=False, visual_research=False, artifact_review=False)
        db.execute("DELETE FROM viewers WHERE expires<=?", (clock(),))
        if db.execute("SELECT COUNT(*) FROM viewers WHERE project=? AND generation=?", (pid, gen)).fetchone()[0] >= 16:
            raise HTTPException(429, "Too many active project viewers")
        token = "mh-project-" + secrets.token_urlsafe(32)
        db.execute("INSERT INTO viewers VALUES(?,?,?,?,?)",
                   (hashed(token),pid,gen,clock()+VIEWER_TTL,grant.model_dump_json()))
    return token


def revoke(token):
    if TOKEN.fullmatch(token):
        with LOCK, database() as db:
            db.execute("DELETE FROM grants WHERE digest=?", (hashed(token),))
            db.execute("DELETE FROM viewers WHERE digest=?", (hashed(token),))


def resolve(token, *, clock=time.time):
    if not TOKEN.fullmatch(token):
        return None
    with LOCK, database() as db:
        row = db.execute("""SELECT grants.grant FROM grants JOIN projects
            ON projects.id=grants.project AND projects.generation=grants.generation
            WHERE grants.digest=? AND expires>? AND projects.state='active'""",
                         (hashed(token), clock())).fetchone()
        if row is None:
            row = db.execute("""SELECT viewers.grant FROM viewers JOIN projects
                ON projects.id=viewers.project AND projects.generation=viewers.generation
                WHERE viewers.digest=? AND expires>? AND projects.state='active'""",
                             (hashed(token),clock())).fetchone()
    return ProjectGrant.model_validate_json(row[0]) if row else None


# An explicit allowlist: no remote MCP, Explorer, metrics, admin or unknown
# future HTTP routes via a scoped credential. Review remains independently
# authorized by the existing review key at the handler.
SCOPED_ROUTES = {
    ("GET", "/knowledge/info"), ("POST", "/knowledge/search"), ("POST", "/knowledge/context-search"),
    ("POST", "/knowledge/symbol"), ("PUT", "/knowledge/source"),
    ("GET", "/knowledge/sources"), ("GET", "/knowledge/sync-state"),
    ("GET", "/knowledge/statistics"), ("POST", "/knowledge/inspect"),
    ("POST", "/knowledge/remove-source"), ("GET", "/memory/search"),
    ("POST", "/memory"), ("POST", "/learning/candidates"), ("GET", "/learning/candidates"),
    ("GET", "/learning/approved"), ("GET", "/intelligence/outcomes"),
    ("POST", "/intelligence/outcomes"), ("GET", "/internal/projects/scope"),
    ("DELETE", "/internal/projects/session"), ("GET", "/internal/projects/events"),
}


VIEWER_ROUTES = {
    ("GET","/internal/projects/scope"), ("DELETE","/internal/projects/session"),
    ("GET","/knowledge/info"), ("GET","/knowledge/statistics"), ("GET","/knowledge/sources"),
    ("POST","/knowledge/search"), ("POST","/knowledge/symbol"), ("POST","/knowledge/inspect"),
    ("GET","/memory/search"), ("GET","/learning/candidates"), ("GET","/learning/approved"),
    ("GET","/intelligence/outcomes"),
}


def allowed_route(method, path, grant=None):
    if grant is not None:
        if path == "/internal/projects/goal":
            return not grant.read_only and grant.goal_workflow and method in ("GET", "POST")
        if grant.read_only:
            return ((method,path) in VIEWER_ROUTES or
                    (method=="GET" and re.fullmatch(r"/learning/candidates/[0-9]+",path)))
        if not grant.notes and path.startswith("/memory"):
            return False
        if not grant.learning and path.startswith("/learning"):
            return False
    return ((method, path) in SCOPED_ROUTES or
            (method == "DELETE" and re.fullmatch(r"/memory/[0-9]+", path)) or
            (method == "GET" and re.fullmatch(r"/learning/candidates/[0-9]+", path)) or
            (method == "POST" and re.fullmatch(r"/learning/candidates/[0-9]+/(review|resolve)", path)))


def project_event_store(grant):
    from .project_events import EventStore
    return EventStore(project_storage_root() / grant.namespace / "knowledge-events.db",
                      ProjectGeneration(project_id=grant.project_id, generation=grant.generation))


async def knowledge_event(grant, trace, stage, outcome, duration=None, *, span=None,parent=None):
    from .project_events import Event
    event = Event(producer="knowledge", session_id=grant.session_id, trace_id=trace,
                  component="knowledge", stage=stage, outcome=outcome, duration_ms=duration,
                  span_id=span,parent_span_id=parent)
    try:
        # Keep SQLite I/O off the service's async request loop.
        await anyio.to_thread.run_sync(project_event_store(grant).add, event)
    except (OSError, sqlite3.Error):
        logging.getLogger(__name__).warning("Project Knowledge event persistence unavailable")


class ScopedMiddleware:
    """Hold the generation lease until the ASGI request has fully returned."""
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        request = Request(scope)
        auth = request.headers.getlist("authorization")
        if not any(value.startswith("Bearer mh-project-") for value in auth):
            # All legacy data routes, including the mounted MCP/Explorer, are
            # fenced. Only non-data health/metrics and exact administration
            # routes can continue. Unknown routes are fenced by default.
            if request.url.path in ("/health", "/metrics", "/metrics/",
                    "/internal/projects/session", "/internal/projects/scope",
                    "/internal/projects/reset", "/internal/projects/revoke", "/internal/projects/viewer", "/internal/projects/goal-owner",
                    "/explorer", "/explorer/", "/explorer/style.css", "/explorer/app.js",
                    "/internal/projects/legacy-inventory", "/internal/projects/legacy-freeze",
                    "/internal/projects/legacy-backup", "/internal/projects/legacy-thaw"):
                return await self.app(scope, receive, send)
            with LOCK:
                state = legacy_gate()["state"]
                if state == "open":
                    ACTIVE[LEGACY] += 1
            if state != "open":
                return await JSONResponse({"detail": "Legacy knowledge access is " + state},
                                          status_code=503 if state == "frozen" else 410)(scope, receive, send)
            try:
                return await self.app(scope, receive, send)
            finally:
                with LOCK:
                    ACTIVE[LEGACY] -= 1
                    if ACTIVE[LEGACY] == 0:
                        del ACTIVE[LEGACY]
        grant = None
        with LOCK:
            if len(auth) == 1 and auth[0].startswith("Bearer mh-project-"):
                grant = resolve(auth[0][7:])
            if grant is None:
                error = JSONResponse({"detail": "Invalid or revoked project session"}, status_code=401)
            elif not allowed_route(request.method, request.url.path, grant):
                error = JSONResponse({"detail": "Route not available to project sessions"}, status_code=403)
            else:
                error = None
                ACTIVE[grant.namespace] += 1
        if error is not None:
            return await error(scope, receive, send)
        context = storage_scope.set(StorageScope(grant, grant))
        record = not grant.read_only and (not request.url.path.startswith("/internal/")
                                          or request.url.path == "/internal/projects/goal")
        stage = re.sub(r"/[0-9]+", "/id", request.url.path).strip("/").replace("/", "_").replace("-", "_")
        from .project_events import request_correlation
        trace,parent=request_correlation(request.headers)
        span=uuid4()
        status = 0
        returned = False
        started = time.monotonic()
        async def observed_send(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)
        try:
            if record:
                await knowledge_event(grant, trace, stage, "started",span=span,parent=parent)
            result = await self.app(scope, receive, observed_send)
            returned = True
            return result
        finally:
            try:
                if record:
                    with anyio.CancelScope(shield=True):
                        await knowledge_event(grant, trace, stage,
                            "completed" if returned and 200 <= status < 400 else "failed",
                            int((time.monotonic()-started)*1000),span=span,parent=parent)
            finally:
                storage_scope.reset(context)
                with LOCK:
                    ACTIVE[grant.namespace] -= 1
                    if ACTIVE[grant.namespace] == 0:
                        del ACTIVE[grant.namespace]


def legacy_gate():
    """Persistent admission state; caller holds LOCK during admission."""
    if not (project_storage_root() / "registry.db").exists():
        return {"state": "open", "backup": None}
    with database() as db:
        state, backup = db.execute("SELECT state,backup FROM legacy_gate WHERE id=1").fetchone()
    return {"state": state, "backup": backup}


def freeze_legacy():
    with LOCK, database() as db:
        db.execute("UPDATE legacy_gate SET state='frozen' WHERE id=1 AND state='open'")
        state, backup = db.execute("SELECT state,backup FROM legacy_gate WHERE id=1").fetchone()
        return {"state": state, "backup": backup, "active_requests": ACTIVE.get(LEGACY, 0)}


def require_frozen():
    with LOCK:
        state = legacy_gate()
        if state["state"] != "frozen" or ACTIVE.get(LEGACY):
            raise HTTPException(409, "Freeze legacy access and wait for in-flight requests to drain")
        return state


def require_repository(rid, *, optional=False):
    scope = storage_scope.get()
    if scope is not None and scope.grant is not None:
        if rid is None and optional:
            return
        if not scope.grant.allows(rid):
            raise HTTPException(403, "Repository outside project grant")


def reset_generation(generation, *, delete=False, remove=None):
    """Fence the old generation even on interrupted deletion; retry safely."""
    pid, gen = str(generation.project_id), generation.generation
    with LOCK:
        with database() as db:
            row = db.execute("SELECT generation,state FROM projects WHERE id=?", (pid,)).fetchone()
            expected = (gen, "active"), (gen, "resetting")
            target = (gen, "deleted") if delete else (gen+1, "active")
            if row == target:
                return {"generation": target[0], "state": target[1], "complete": True}
            action = "delete" if delete else "reset"
            intent = db.execute("SELECT action FROM reset_intents WHERE project=? AND generation=?", (pid, gen)).fetchone()
            if intent and intent[0] != action:
                raise HTTPException(409, "Pending operation has a different reset/delete intent")
            if row is None and gen == 1:
                db.execute("INSERT INTO projects VALUES (?,1,'resetting')", (pid,))
            elif row not in expected:
                raise HTTPException(409, "Unexpected project generation")
            else:
                db.execute("UPDATE projects SET state='resetting' WHERE id=?", (pid,))
            db.execute("INSERT OR IGNORE INTO reset_intents VALUES(?,?,?)", (pid, gen, action))
            db.execute("DELETE FROM grants WHERE project=?", (pid,))
            db.execute("DELETE FROM viewers WHERE project=?", (pid,))
        if ACTIVE.get(generation.namespace):
            raise HTTPException(409, "Project fenced; retry after in-flight requests drain")
        if remove is None:
            remove = remove_storage
        remove(generation)
        with database() as db:
            db.execute("UPDATE projects SET generation=?, state=? WHERE id=?", (*target, pid))
            db.execute("DELETE FROM grant_policy WHERE project=? AND generation=?", (pid, gen))
            db.execute("DELETE FROM reset_intents WHERE project=? AND generation=?", (pid, gen))
        return {"generation": target[0], "state": target[1], "complete": True}


def remove_storage(generation):
    """Only matching project-generation collections, including old embedder revisions."""
    from .knowledge import Knowledge, LOCK as KNOWLEDGE_LOCK
    ctx = storage_scope.set(StorageScope(generation))
    try:
        with KNOWLEDGE_LOCK:
            knowledge = Knowledge()
            suffix = "_" + generation.namespace
            for collection in knowledge.db.get_collections().collections:
                if re.fullmatch(r"knowledge_v2_[a-f0-9]{12}" + re.escape(suffix), collection.name):
                    knowledge.db.delete_collection(collection.name)
                    if knowledge.db.collection_exists(collection.name):
                        raise RuntimeError("Project collection cleanup not acknowledged")
            folder = project_storage_root() / generation.namespace
            if folder.exists():
                shutil.rmtree(folder)
            if folder.exists():
                raise RuntimeError("Project database cleanup incomplete")
            knowledge.db.close()
    finally:
        storage_scope.reset(ctx)


def configure_routes(app, legacy_key, admin_key):
    router = APIRouter(prefix="/internal/projects")
    @router.post("/session")
    def register(grant: ProjectGrant, request: Request):
        require_admin(request, legacy_key, admin_key)
        return JSONResponse({"api_key": issue(grant), "expires_in": SESSION_TTL},
                            headers={"Cache-Control": "no-store"})

    @router.post("/viewer")
    def viewer(generation: ProjectGeneration, request: Request):
        require_admin(request, legacy_key, admin_key)
        return JSONResponse({"api_key":issue_viewer(generation),"expires_in":VIEWER_TTL,
                             "project_id":str(generation.project_id),"generation":generation.generation,"read_only":True},
                            headers={"Cache-Control":"no-store"})

    @router.delete("/session")
    def close_session(request: Request):
        token = request.headers.get("authorization", "").removeprefix("Bearer ")
        if storage_scope.get() is None:
            raise HTTPException(403, "Project session required")
        revoke(token)
        return {"revoked": True}

    @router.get("/scope")
    def scope():
        active = storage_scope.get()
        if active is None or active.grant is None:
            raise HTTPException(403, "Project session required")
        return JSONResponse(active.grant.model_dump(mode="json"), headers={"Cache-Control": "no-store"})

    @router.get("/events")
    def project_events(after: int = 0):
        active = storage_scope.get()
        if active is None or active.grant is None or active.grant.read_only:
            raise HTTPException(403, "Project writer required")
        if after < 0 or after >= 2**63:
            raise HTTPException(400, "Invalid cursor")
        rows, lost = project_event_store(active.grant).snapshot(
            session=active.grant.session_id, after=after, limit=256)
        return JSONResponse({"events":rows, "known_lost":lost},headers={"Cache-Control":"no-store"})

    # Goal storage is distinct from searchable Knowledge and cannot grant tools
    # or mutate a project's access. Model-writable transitions are advisory;
    # only independent admin-authenticated host/owner operations admit evidence.
    from .goal_workflow import GoalStore, Change, GoalConflict, MAX_STATE_BYTES

    def objective_store(generation):
        return GoalStore(project_storage_root() / generation.namespace / "goal.db")

    async def objective_body(request):
        import asyncio
        try:
            raw = bytearray()
            async with asyncio.timeout(10):
                async for part in request.stream():
                    raw.extend(part)
                    if len(raw) > MAX_STATE_BYTES:
                        raise HTTPException(413, "Objective request exceeds budget")
            return json.loads(raw)
        except (ValueError, TimeoutError, RecursionError):
            raise HTTPException(400, "Invalid objective request") from None

    def active_objective():
        scope = storage_scope.get()
        if scope is None or scope.grant is None or scope.grant.read_only or not scope.grant.goal_workflow:
            raise HTTPException(403, "Project objective capability required")
        return objective_store(scope.generation)

    def objective_response(state):
        return JSONResponse({"goal": state.view() if state else None}, headers={"Cache-Control": "no-store"})

    def mutate(store, change, owner=False, grant=None, reviewer=False):
        try:
            return objective_response(store.apply(change, owner=owner,
                descriptors=grant.goal_checks if grant else (),session=grant.session_id if grant else None,reviewer=reviewer,
                adaptive_vision_alias=grant.adaptive_vision_alias if grant else None))
        except PermissionError:
            raise HTTPException(403, "Owner-only objective operation") from None
        except GoalConflict as exc:
            raise HTTPException(409, str(exc)) from None
        except ValueError:
            raise HTTPException(400, "Invalid objective transition") from None

    @router.get("/goal")
    def read_goal():
        return objective_response(active_objective().read())

    @router.post("/goal")
    async def change_goal(request: Request):
        store = active_objective()
        try:
            change = Change.model_validate(await objective_body(request))
        except ValueError:
            raise HTTPException(400, "Invalid objective mutation") from None
        grant=storage_scope.get().grant
        reviewer=False
        if change.action in ("semantic_start","semantic_finish"):
            import hmac
            from .semantic_contracts import proof
            values=request.headers.getlist("x-harness-goal-review-proof")
            reviewer=bool(len(values)==1 and legacy_key and re.fullmatch(r"[a-f0-9]{64}",values[0])
                          and hmac.compare_digest(values[0],proof(legacy_key,grant,change)))
            if not reviewer:
                raise HTTPException(403,"Trusted semantic reviewer required")
        return await anyio.to_thread.run_sync(mutate, store, change, False, grant, reviewer)

    @router.post("/goal-owner")
    async def owner_goal(request: Request):
        require_admin(request, legacy_key, admin_key)
        try:
            data = await objective_body(request)
            if not isinstance(data, dict) or set(data) - {"scope", "change", "history"} or "scope" not in data:
                raise ValueError("Invalid envelope")
            generation = ProjectGeneration.model_validate(data["scope"])
            change = Change.model_validate(data["change"]) if "change" in data else None
            history = data.get("history", False)
            if type(history) is not bool or (history and change):
                raise ValueError("Invalid objective operation")
        except (ValueError, KeyError, TypeError):
            raise HTTPException(400, "Invalid owner objective request") from None

        def operate():
            # Exact generation admission and lock also serialize with reset.
            pid, gen = str(generation.project_id), generation.generation
            with LOCK, database() as db:
                row = db.execute("SELECT generation,state FROM projects WHERE id=?", (pid,)).fetchone()
                if row is None and gen == 1:
                    if change is not None and change.action == "owner_set":
                        db.execute("INSERT INTO projects VALUES (?,1,'active')", (pid,))
                    elif change is None:
                        return objective_response(None)
                    else:
                        raise HTTPException(409, "Unknown project generation")
                elif row != (gen, "active"):
                    raise HTTPException(409, "Project generation unavailable")
                if change is not None:
                    # Owners replace objectives/review the final artifact only
                    # while the project writer is inactive. No live takeover.
                    if ACTIVE.get(generation.namespace) or db.execute(
                            "SELECT 1 FROM grants WHERE project=? AND expires>?",(pid,time.time())).fetchone():
                        raise HTTPException(409, "Stop the project before owner objective changes")
                    return mutate(objective_store(generation), change, True)
                if history:
                    rows = objective_store(generation).history()
                    # Bounded audit summaries; don't repeat raw goal documents.
                    return JSONResponse({"history": [{"revision": r.revision, "id":str(r.id),
                        "updated_at": r.updated_at.isoformat(), "status":r.status(),
                        "model_calls":r.model_calls,"attempts":len(r.attempts),"evidence":len(r.evidence),"check_runs":r.check_count,"semantic_calls_reserved":r.semantic_calls_reserved} for r in rows]},
                        headers={"Cache-Control":"no-store"})
                return objective_response(objective_store(generation).read())
        return await anyio.to_thread.run_sync(operate)

    @router.post("/reset")
    def reset(generation: ProjectGeneration, request: Request, delete: bool = False):
        require_admin(request, legacy_key, admin_key)
        return reset_generation(generation, delete=delete)

    @router.post("/revoke")
    def recover(grant: ProjectGeneration, request: Request):
        require_admin(request, legacy_key, admin_key)
        with LOCK, database() as db:
            db.execute("DELETE FROM grants WHERE project=? AND generation=?",
                       (str(grant.project_id), grant.generation))
        return {"revoked": True}

    @router.get("/legacy-inventory")
    def legacy_inventory(request: Request):
        require_admin(request, legacy_key, admin_key)
        from .legacy_migration import inventory
        return inventory()

    @router.post("/legacy-freeze")
    def legacy_freeze(request: Request):
        require_admin(request, legacy_key, admin_key)
        return freeze_legacy()

    @router.post("/legacy-backup")
    def legacy_backup(request: Request):
        require_admin(request, legacy_key, admin_key)
        from .legacy_migration import backup
        return backup()

    @router.post("/legacy-thaw")
    def legacy_thaw(request: Request):
        require_admin(request, legacy_key, admin_key)
        from .legacy_migration import thaw
        return thaw()

    app.include_router(router)
    app.add_middleware(ScopedMiddleware)
