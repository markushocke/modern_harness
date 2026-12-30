"""Durable server-side project admission and generation fencing.

The service runs a single API process, as does the existing Knowledge writer.
All scoped requests hold a lease for the complete HTTP operation. Reset
revokes first, then refuses cleanup until in-flight leases have drained.
"""
from contextlib import closing, contextmanager
import hashlib
import hmac
import re
import secrets
import shutil
import sqlite3
import time
from collections import Counter
from threading import RLock

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from .project_namespace import (ProjectGeneration, ProjectGrant, StorageScope,
                                storage_scope, project_storage_root)
from .contracts import PUBLIC_RESEARCH_ID

TOKEN = re.compile(r"mh-project-[A-Za-z0-9_-]{43}")
SESSION_TTL = 24 * 3600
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
    if len(set(grant.repositories)) != len(grant.repositories) or PUBLIC_RESEARCH_ID in map(str, grant.repositories):
        raise HTTPException(400, "Invalid project repository grant")
    with LOCK, database() as db:
        row = db.execute("SELECT generation,state FROM projects WHERE id=?", (project,)).fetchone()
        if row is None:
            if gen != 1:
                raise HTTPException(409, "Unknown initial generation")
            db.execute("INSERT INTO projects VALUES (?,1,'active')", (project,))
        elif row != (gen, "active"):
            raise HTTPException(409, "Project generation is unavailable")
        import json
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


def revoke(token):
    if TOKEN.fullmatch(token):
        with LOCK, database() as db:
            db.execute("DELETE FROM grants WHERE digest=?", (hashed(token),))


def resolve(token, *, clock=time.time):
    if not TOKEN.fullmatch(token):
        return None
    with LOCK, database() as db:
        row = db.execute("""SELECT grants.grant FROM grants JOIN projects
            ON projects.id=grants.project AND projects.generation=grants.generation
            WHERE grants.digest=? AND expires>? AND projects.state='active'""",
                         (hashed(token), clock())).fetchone()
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
    ("DELETE", "/internal/projects/session"),
}


def allowed_route(method, path):
    return ((method, path) in SCOPED_ROUTES or
            (method == "DELETE" and re.fullmatch(r"/memory/[0-9]+", path)) or
            (method == "GET" and re.fullmatch(r"/learning/candidates/[0-9]+", path)) or
            (method == "POST" and re.fullmatch(r"/learning/candidates/[0-9]+/(review|resolve)", path)))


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
                    "/internal/projects/reset", "/internal/projects/revoke",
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
            elif not allowed_route(request.method, request.url.path):
                error = JSONResponse({"detail": "Route not available to project sessions"}, status_code=403)
            else:
                error = None
                ACTIVE[grant.namespace] += 1
        if error is not None:
            return await error(scope, receive, send)
        context = storage_scope.set(StorageScope(grant, grant))
        try:
            return await self.app(scope, receive, send)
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
