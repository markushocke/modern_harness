"""Local OpenAI-compatible chat/embedding gateway in front of existing LiteLLM.

No agent execution, raw prompt logging, public network fetch or model training.
"""
import asyncio
from contextlib import asynccontextmanager
import hashlib
import hmac
import json
import os
import secrets
import time
from dataclasses import dataclass, field
from collections import Counter as Counts

import anyio
import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from prometheus_client import CollectorRegistry, Counter, Histogram, make_asgi_app
from starlette.requests import ClientDisconnect

from .outcomes import GatewayAudit, LessonRef
from .gateway_context import CHAT_FIELDS, LOCAL_EXTENSIONS, EMBED_FIELDS, Scope, TurnCache, enrich

SESSION_TTL = 24 * 3600
MAX_SESSIONS = 128
MAX_BODY = 8 * 1024 * 1024
SESSION_PATH = "/internal/intelligence/session"
# Existing backend aliases, restricted for scope registration. A deployment
# with different trusted local aliases must set HARNESS_INTELLIGENCE_MODELS.
DEFAULT_MODELS = "coding,coding-dense,coding-fast"


@dataclass
class Session:
    scope: Scope
    expires: float
    cache: TurnCache = field(default_factory=TurnCache)
    last_context: dict = field(default_factory=dict)
    research_requests: list[str] = field(default_factory=list)
    decisions: Counts = field(default_factory=Counts)
    injected_items: int = 0
    completed_2xx: int = 0
    transport_failures: int = 0
    lessons: set = field(default_factory=set)
    lessons_truncated: bool = False

    def observe(self, outcome, references):
        self.decisions[outcome] += 1
        self.injected_items += len(references)
        for ref in references:
            if ref.get("kind") == "approved_lesson":
                pair = (ref["repository_id"], ref["lesson_id"])
                if pair in self.lessons:
                    continue
                if len(self.lessons) >= 128:
                    self.lessons_truncated = True
                    continue
                self.lessons.add(pair)

    def audit(self):
        return GatewayAudit(decisions=dict(self.decisions), injected_items=self.injected_items,
                            completed_2xx=self.completed_2xx, transport_failures=self.transport_failures,
                            lesson_references=tuple(LessonRef(repository_id=rid, lesson_id=i)
                                                    for rid, i in sorted(self.lessons)),
                            lesson_references_truncated=self.lessons_truncated)



def _hash(value):
    return hashlib.sha256(value.encode()).digest()


def _same(a, b):
    return hmac.compare_digest(a.encode(), b.encode())


def _bearer(request):
    headers = request.headers.getlist("authorization")
    if len(headers) != 1 or not headers[0].startswith("Bearer "):
        return ""
    return headers[0][7:]


def error(status, message, code):
    return JSONResponse({"error": {"message": message, "type": "invalid_request_error" if status < 500 else "server_error",
                                   "code": code}}, status_code=status)


async def close_upstream(response):
    with anyio.CancelScope(shield=True):
        await response.aclose()


class OwnedStream(StreamingResponse):
    """Observe disconnects even while the backend is between chunks."""
    def __init__(self, response, *args, **kwargs):
        self.upstream = response
        super().__init__(*args, **kwargs)

    async def __call__(self, scope, receive, send):
        try:
            async with anyio.create_task_group() as tasks:
                async def watch():
                    while True:
                        if (await receive())["type"] == "http.disconnect":
                            tasks.cancel_scope.cancel()
                            return
                tasks.start_soon(watch)
                try:
                    await self.stream_response(send)
                except OSError:
                    pass  # client connection closed
                finally:
                    tasks.cancel_scope.cancel()
        finally:
            # Close even if disconnect occurred before the generator started
            # or while the generator was suspended at yield during send().
            with anyio.CancelScope(shield=True):
                try:
                    await self.body_iterator.aclose()
                finally:
                    await self.upstream.aclose()


async def prepare_until_disconnect(request, prepare):
    """Race retrieval + upstream headers against the ASGI disconnect."""
    result = None
    disconnected = False
    delivered = False
    try:
        async with anyio.create_task_group() as tasks:
            async def watch():
                nonlocal disconnected
                while True:
                    if (await request.receive())["type"] == "http.disconnect":
                        disconnected = True
                        tasks.cancel_scope.cancel()
                        return
            tasks.start_soon(watch)
            result = await prepare()
            tasks.cancel_scope.cancel()
        delivered = not disconnected
        return result if delivered else None
    finally:
        if not delivered and isinstance(result, tuple):
            await close_upstream(result[0])


def local_request(body):
    """Refuse explicit server-side tools and remote media fetch requests.

    Client-side function calls are forwarded unchanged, not executed here.
    The configured LiteLLM provider and deployment's egress policy remain
    trusted; this is not a general Internet firewall for arbitrary backends.
    """
    tools = body.get("tools")
    if tools is not None and (not isinstance(tools, list) or any(
        not isinstance(tool, dict) or tool.get("type") != "function" for tool in tools
    )):
        return False
    messages = body.get("messages")
    if isinstance(messages, list):
        for message in messages:
            if not isinstance(message, dict):
                continue
            content = message.get("content")
            if not isinstance(content, list):
                continue
            for part in content:
                if not isinstance(part, dict):
                    continue
                kind = part.get("type")
                if kind == "image_url":
                    image = part.get("image_url")
                    if not isinstance(image, dict) or not isinstance(image.get("url"), str) or not image["url"].startswith("data:"):
                        return False
                elif kind not in ("text", "input_audio", "refusal"):
                    return False
    return True


def _invalid_constant(value):
    raise ValueError("Invalid JSON constant")


async def limited_body(request):
    chunks = bytearray()
    async with asyncio.timeout(30):
        async for part in request.stream():
            if len(chunks) + len(part) > MAX_BODY:
                return None
            chunks.extend(part)
    return bytes(chunks)


def create_app(*, key, admin_key="", upstream="http://gateway:4000", knowledge="http://knowledge:8001",
               models=DEFAULT_MODELS, upstream_transport=None, knowledge_transport=None, clock=time.monotonic):
    if len(key) < 16 or key == "replace-with-random-secret":
        raise RuntimeError("Set a strong HARNESS_API_KEY")
    if admin_key and (len(admin_key) < 16 or _same(admin_key, key)):
        raise RuntimeError("Set an independent strong HARNESS_GATEWAY_ADMIN_KEY or leave it empty")
    allowed_models = frozenset(m.strip() for m in models.split(",") if m.strip())
    sessions = {}
    registry = CollectorRegistry()
    decisions = Counter("harness_gateway_context", "Context decisions without prompt or repository labels", ["outcome"], registry=registry)
    items = Counter("harness_gateway_context_items", "Reference items injected", registry=registry)
    responses = Counter("harness_gateway_responses", "Upstream transport outcomes (not task success)", ["outcome"], registry=registry)
    lookup = Histogram("harness_gateway_context_seconds", "Context preparation latency", registry=registry)

    @asynccontextmanager
    async def lifespan(app):
        headers = {"Authorization": "Bearer " + key, "Accept-Encoding": "identity"}
        async with (
            httpx.AsyncClient(base_url=upstream.rstrip("/"), headers=headers, trust_env=False,
                              follow_redirects=False, timeout=httpx.Timeout(600, connect=5),
                              transport=upstream_transport) as model_http,
            httpx.AsyncClient(base_url=knowledge.rstrip("/"), headers=headers, trust_env=False,
                              follow_redirects=False, timeout=5, transport=knowledge_transport) as knowledge_http
        ):
            app.state.model_http = model_http
            app.state.knowledge_http = knowledge_http
            yield
        sessions.clear()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.mount("/metrics", make_asgi_app(registry=registry))

    def remove_expired():
        now = clock()
        for token in [token for token, session in sessions.items() if session.expires <= now]:
            del sessions[token]

    def authorized(request):
        token = _bearer(request)
        if token and _same(token, key):
            return True, None
        remove_expired()
        session = sessions.get(_hash(token)) if token.startswith("mh-session-") else None
        return session is not None, session

    @app.get("/health")
    async def health():
        return {"status": "ok", "scoped_sessions_enabled": bool(admin_key)}

    @app.post(SESSION_PATH)
    async def register(request: Request):
        if not admin_key:
            return error(503, "Scoped sessions are not enabled", "sessions_disabled")
        if not _same(_bearer(request), admin_key):
            return error(403, "Independent gateway administrator credential required", "forbidden")
        try:
            raw = await limited_body(request)
            if raw is None or len(raw) > 8192:
                return error(413, "Scope too large", "scope_too_large")
            scope = Scope.model_validate_json(raw)
        except (ValueError, TimeoutError, ClientDisconnect):
            return error(400, "Invalid workspace scope", "invalid_scope")
        if scope.model not in allowed_models:
            return error(403, "Model is not approved for scoped retrieval", "model_not_allowed")
        remove_expired()
        if len(sessions) >= MAX_SESSIONS:
            return error(503, "Too many active scoped sessions", "session_capacity")
        token = "mh-session-" + secrets.token_urlsafe(32)
        sessions[_hash(token)] = Session(scope, clock() + SESSION_TTL)
        return JSONResponse({"api_key": token, "expires_in": SESSION_TTL}, headers={"Cache-Control": "no-store"})

    @app.delete(SESSION_PATH)
    async def revoke(request: Request):
        token = _bearer(request)
        if not token.startswith("mh-session-"):
            return error(403, "Session credential required", "forbidden")
        # Idempotent; an expired or previously revoked token must not reveal scope.
        sessions.pop(_hash(token), None)
        return Response(status_code=204)

    @app.get(SESSION_PATH + "/context")
    async def session_context(request: Request):
        ok, session = authorized(request)
        if not ok or session is None:
            return error(403, "Scoped session credential required", "forbidden")
        return JSONResponse(session.last_context, headers={"Cache-Control": "no-store"})

    @app.get(SESSION_PATH + "/research")
    async def session_research(request: Request):
        ok, session = authorized(request)
        if not ok or session is None:
            return error(403, "Scoped session credential required", "forbidden")
        return JSONResponse({"topics": session.research_requests}, headers={"Cache-Control": "no-store"})

    @app.get(SESSION_PATH + "/audit")
    async def session_audit(request: Request):
        ok, session = authorized(request)
        if not ok or session is None:
            return error(403, "Scoped session credential required", "forbidden")
        return JSONResponse(session.audit().model_dump(mode="json"), headers={"Cache-Control": "no-store"})

    async def forward(request, path):
        ok, session = authorized(request)
        scope = session.scope if session else None
        if not ok:
            return error(401, "Invalid or expired API credential", "unauthorized")
        outcome, count, raw = "unscoped", 0, None
        if request.method == "POST":
            try:
                raw = await limited_body(request)
            except ClientDisconnect:
                return Response(status_code=499)
            except TimeoutError:
                return error(408, "Request body timed out", "request_timeout")
            if raw is None:
                return error(413, "Request too large", "request_too_large")
            try:
                body = json.loads(raw, parse_constant=_invalid_constant)
            except (ValueError, UnicodeError, RecursionError):
                return error(400, "Invalid JSON", "invalid_json")
            if not isinstance(body, dict):
                return error(400, "Expected a JSON object", "invalid_json")
            fields = CHAT_FIELDS | LOCAL_EXTENSIONS if path == "/v1/chat/completions" else EMBED_FIELDS
            if set(body) - fields:
                return error(400, "Unsupported request fields (routing overrides are not accepted)", "unsupported_fields")
            if not local_request(body):
                return error(400, "Only client-side function tools and inline media are accepted", "remote_execution_not_allowed")
            model = body.get("model")
            if not isinstance(model, str) or model not in allowed_models | {"embedding"}:
                return error(403, "Model is not an operator-configured local alias", "model_not_allowed")
            if scope is not None and (path != "/v1/chat/completions" or model != scope.model):
                return error(403, "Request outside registered model scope", "model_not_allowed")
        async def prepare():
            nonlocal raw, outcome, count
            if scope is not None and request.method == "POST":
                with lookup.time():
                    raw, outcome, references = await enrich(body, raw, scope, app.state.knowledge_http,
                                                            session.cache, session.research_requests)
                count = len(references)
                session.last_context.update(outcome=outcome, items=count, references=references)
                session.observe(outcome, references)
            # Ordinary key is deliberately raw: internal learning/model
            # benchmarks and unregistered clients cannot recursively augment.
            decisions.labels(outcome).inc()
            items.inc(count)
            headers = {"Content-Type": "application/json"} if raw is not None else {}
            outgoing = app.state.model_http.build_request(request.method, path, content=raw, headers=headers)
            try:
                upstream_response = await app.state.model_http.send(outgoing, stream=True)
                return (upstream_response, outcome, count)
            except httpx.TimeoutException:
                responses.labels("timeout").inc()
                if session:
                    session.transport_failures += 1
                return error(504, "Inference gateway timed out", "upstream_timeout")
            except httpx.HTTPError:
                responses.labels("unavailable").inc()
                if session:
                    session.transport_failures += 1
                return error(502, "Inference gateway unavailable", "upstream_unavailable")

        prepared = await prepare_until_disconnect(request, prepare)
        if prepared is None:
            responses.labels("client_disconnected").inc()
            if session:
                session.transport_failures += 1
            return Response(status_code=499)
        if isinstance(prepared, Response):
            return prepared
        upstream_response, outcome, count = prepared
        # Keep the bytes, SSE event framing, status and tool/reasoning/usage
        # fields. No content rewriting, retry, buffering or synthesized completion.
        response_headers = {k: v for k, v in upstream_response.headers.items()
                            if k.lower() in {"content-type", "content-encoding", "retry-after", "x-request-id"}}
        response_headers.update({"X-Harness-Context": outcome, "X-Harness-Context-Items": str(count),
                                 "Cache-Control": "no-store", "X-Accel-Buffering": "no"})

        async def chunks():
            completed = False
            try:
                async for part in upstream_response.aiter_raw():
                    yield part
                completed = True
            finally:
                responses.labels(f"http_{upstream_response.status_code // 100}xx" if completed else "stream_interrupted").inc()
                if session and request.method == "POST":
                    if completed and 200 <= upstream_response.status_code < 300:
                        session.completed_2xx += 1
                    else:
                        session.transport_failures += 1
                await close_upstream(upstream_response)

        return OwnedStream(upstream_response, chunks(), status_code=upstream_response.status_code,
                           headers=response_headers)

    @app.get("/v1/models")
    async def models_route(request: Request):
        return await forward(request, "/v1/models")

    @app.post("/v1/chat/completions")
    async def chat(request: Request):
        return await forward(request, "/v1/chat/completions")

    @app.post("/v1/embeddings")
    async def embeddings(request: Request):
        return await forward(request, "/v1/embeddings")

    return app


def from_env():
    return create_app(key=os.environ["HARNESS_API_KEY"], admin_key=os.getenv("HARNESS_GATEWAY_ADMIN_KEY", ""),
                      models=os.getenv("HARNESS_INTELLIGENCE_MODELS", DEFAULT_MODELS),
                      upstream=os.getenv("HARNESS_UPSTREAM_URL", "http://gateway:4000"),
                      knowledge=os.getenv("HARNESS_KNOWLEDGE_URL", "http://knowledge:8001"))
