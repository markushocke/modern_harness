"""Local OpenAI-compatible chat/embedding gateway in front of existing LiteLLM.

No agent execution, raw prompt logging, direct public Internet fetch or model training.
"""
import asyncio
from contextlib import asynccontextmanager, AsyncExitStack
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
from fastapi import FastAPI, Request, Query
from fastapi.responses import JSONResponse, Response, StreamingResponse
from prometheus_client import CollectorRegistry, Counter, Histogram, make_asgi_app
from starlette.requests import ClientDisconnect

from .outcomes import GatewayAudit, LessonRef, LiveReference
from .artifact_review import CaptureRequest, CaptureView, review
from .lifecycle_config import LiveResearch
from .live_research import LiveState, LiveDiscovery
from .gateway_context import CHAT_FIELDS, LOCAL_EXTENSIONS, EMBED_FIELDS, Scope, TurnCache, enrich
from .gateway_timeouts import LOCAL_RETRIEVAL_TIMEOUT_SECONDS, UPSTREAM_INFERENCE_TIMEOUT_SECONDS
from .project_gateway import ScopedKnowledge, ResearchTraceHTTP
from .project_namespace import ProjectGrant
from .project_events import RemoteEvents,request_correlation,request_agent_ids
from .usage_observer import UsageObserver
from .context_limits import (LEGACY_CONTEXT_LIMIT, MAX_CONTEXT_TOKENS, DEFAULT_REQUEST_BYTES,
                             MAX_REQUEST_BYTES, MAX_INFERENCE_TIMEOUT)
from uuid import uuid4

SESSION_TTL = 24 * 3600
MAX_SESSIONS = 128
MAX_BODY = DEFAULT_REQUEST_BYTES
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
    live: LiveState = field(default_factory=LiveState)
    live_references: dict = field(default_factory=dict)
    project_grant: ProjectGrant | None = None
    project_knowledge: ScopedKnowledge | None = field(default=None, repr=False)
    events: RemoteEvents = field(default_factory=RemoteEvents)
    goal_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    goal_auto_attempts: int = 0

    def event(self, trace, stage, outcome, **data):
        if self.project_grant is not None:
            self.events.append(self.project_grant.session_id, trace, stage, outcome, **data)

    def knowledge(self, app, trace=None,parent=None):
        return self.project_knowledge.traced(trace,parent) if self.project_knowledge else app.state.knowledge_http

    def discovery(self, app, trace=None,parent=None):
        if not self.project_knowledge:
            return app.state.discovery
        scoped = self.knowledge(app, trace,parent).discovery(app.state.discovery, self.project_grant)
        if scoped is not None and trace is not None:
            original = scoped.observe
            def observe(event, amount=1):
                original(event, amount)
                outcome = ("failed" if event.endswith("_failures") or event == "failed"
                           else "incomplete" if event.endswith("_incomplete") else "observed")
                self.event(trace, "research_" + event, outcome, count=amount, component="research",parent_span_id=parent)
            scoped.observe = observe
            def emit(stage,outcome,**values):
                self.event(trace,stage,outcome,component="research",parent_span_id=parent,**values)
            scoped.model = ResearchTraceHTTP(scoped.model,emit)
            scoped.broker = ResearchTraceHTTP(scoped.broker,emit)
        return scoped

    def observe_live(self, references):
        for ref in references:
            if ref.get("kind") == "live_public_reference":
                source = LiveReference(source=ref["source"], digest=ref["digest"], retrieved_at=ref["retrieved_at"])
                if len(self.live_references) < 36:
                    self.live_references.setdefault((source.source, source.digest), source)

    def observe(self, outcome, references):
        self.decisions[outcome] += 1
        self.injected_items += len(references)
        self.observe_live(references)
        for ref in references:
            if ref.get("kind") in ("approved_lesson", "approved_public_lesson"):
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
                            lesson_references_truncated=self.lessons_truncated,
                            live_research=self.live.audit(), live_references=tuple(self.live_references.values()),
                            deep_reports=tuple(self.live.deep_reports),
                            deep_reports_truncated=self.live.deep_reports_truncated,
                            artifact_review=self.live.review_plan.receipt() if self.live.review_plan else None)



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


async def limited_body(request, limit=None):
    limit = MAX_BODY if limit is None else limit
    chunks = bytearray()
    async with asyncio.timeout(30):
        async for part in request.stream():
            if len(chunks) + len(part) > limit:
                return None
            chunks.extend(part)
    return bytes(chunks)


def create_app(*, key, admin_key="", upstream="http://gateway:4000", knowledge="http://knowledge:8001",
               models=DEFAULT_MODELS, upstream_transport=None, knowledge_transport=None, clock=time.monotonic,
               live_policy=None, research_url="", research_key="", research_transport=None,
               context_limit=LEGACY_CONTEXT_LIMIT, request_limit=None,
               inference_timeout=None, tokenizer_specs=None):
    if len(key) < 16 or key == "replace-with-random-secret":
        raise RuntimeError("Set a strong HARNESS_API_KEY")
    if admin_key and (len(admin_key) < 16 or _same(admin_key, key)):
        raise RuntimeError("Set an independent strong HARNESS_GATEWAY_ADMIN_KEY or leave it empty")
    if live_policy is not None:
        from urllib.parse import urlsplit
        endpoint = urlsplit(research_url)
        if (not admin_key or len(research_key) < 16 or research_key in (key, admin_key)
                or endpoint.scheme not in ("http", "https") or not endpoint.hostname
                or endpoint.username or endpoint.password or endpoint.query or endpoint.fragment):
            raise RuntimeError("Live research requires a trusted broker and independent research key")
        live_policy = LiveResearch.model_validate(live_policy)
    allowed_models = frozenset(m.strip() for m in models.split(",") if m.strip())
    if (live_policy and live_policy.deep and live_policy.deep.visual
            and live_policy.deep.visual.model_alias not in allowed_models):
        raise RuntimeError("Visual research requires an explicitly allowed local vision model")
    if (type(context_limit) is not int or not 1024 <= context_limit <= MAX_CONTEXT_TOKENS or
            (request_limit is not None and (type(request_limit) is not int or not 1024*1024 <= request_limit <= MAX_REQUEST_BYTES)) or
            (inference_timeout is not None and (type(inference_timeout) is not int or
             not 30 <= inference_timeout <= MAX_INFERENCE_TIMEOUT))):
        raise ValueError("Invalid gateway context, transport or timeout ceiling")
    inference_timeout = UPSTREAM_INFERENCE_TIMEOUT_SECONDS if inference_timeout is None else inference_timeout
    tokenizer_specs = tokenizer_specs if tokenizer_specs is not None else {}
    if not isinstance(tokenizer_specs, dict) or not set(tokenizer_specs) <= allowed_models:
        raise ValueError("Tokenizer aliases must be configured local models")
    from .tokenizer_budget import OfflineTokenizer
    tokenizers = {}
    for alias, spec in tokenizer_specs.items():
        if not isinstance(spec, dict) or set(spec) != {"path", "sha256"}:
            raise ValueError("Invalid tokenizer artifact declaration")
        tokenizers[alias] = OfflineTokenizer(**spec)
    sessions = {}
    registry = CollectorRegistry()
    decisions = Counter("harness_gateway_context", "Context decisions without prompt or repository labels", ["outcome"], registry=registry)
    items = Counter("harness_gateway_context_items", "Reference items injected", registry=registry)
    responses = Counter("harness_gateway_responses", "Upstream transport outcomes (not task success)", ["outcome"], registry=registry)
    lookup = Histogram("harness_gateway_context_seconds", "Context preparation latency", registry=registry)
    research_events = Counter("harness_gateway_live_research", "Live research events, without queries or sources",
                              ["event"], registry=registry)

    @asynccontextmanager
    async def lifespan(app):
        headers = {"Authorization": "Bearer " + key, "Accept-Encoding": "identity"}
        async with (
            httpx.AsyncClient(base_url=upstream.rstrip("/"), headers=headers, trust_env=False,
                              follow_redirects=False, timeout=httpx.Timeout(inference_timeout, connect=5),
                              transport=upstream_transport) as model_http,
            httpx.AsyncClient(base_url=knowledge.rstrip("/"), headers=headers, trust_env=False,
                              follow_redirects=False, timeout=LOCAL_RETRIEVAL_TIMEOUT_SECONDS, transport=knowledge_transport) as knowledge_http
        ):
            app.state.model_http = model_http
            app.state.knowledge_http = knowledge_http
            app.state.discovery = None
            async with AsyncExitStack() as stack:
                if live_policy is not None:
                    broker = await stack.enter_async_context(httpx.AsyncClient(
                        base_url=research_url.rstrip("/"), headers={"Authorization": "Bearer " + research_key,
                            "Accept-Encoding": "identity"}, trust_env=False, follow_redirects=False,
                        timeout=httpx.Timeout(live_policy.timeout_seconds, connect=5), transport=research_transport))
                    app.state.discovery = LiveDiscovery(live_policy, model_http, broker,
                        knowledge_http=knowledge_http, credentials=(key, admin_key, research_key), observe=lambda event, amount=1: research_events.labels(event).inc(amount))
                yield
        sessions.clear()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.mount("/metrics", make_asgi_app(registry=registry))

    def remove_expired():
        now = clock()
        for token in [token for token, session in sessions.items() if session.expires <= now]:
            del sessions[token]

    async def authorized(request):
        token = _bearer(request)
        if token and _same(token, key):
            return True, None
        remove_expired()
        session = sessions.get(_hash(token)) if token.startswith("mh-session-") else None
        if session is not None and session.project_knowledge:
            try:
                if await session.project_knowledge.grant() != session.project_grant:
                    return False, None
            except (httpx.HTTPError, ValueError):
                return False, None
        return session is not None, session

    @app.get("/health")
    async def health():
        return {"status": "ok", "scoped_sessions_enabled": bool(admin_key), "live_research_enabled": live_policy is not None,
                "configured_context_limit": context_limit, "request_limit_bytes": request_limit or MAX_BODY,
                "inference_timeout_seconds": inference_timeout, "native_context_verified": False}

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
        if scope.context > context_limit:
            return error(409, "Requested context exceeds the configured gateway ceiling", "context_limit")
        if scope.context > LEGACY_CONTEXT_LIMIT and not scope.estimated_context:
            scope = scope.model_copy(update={"estimated_context": True})
        if scope.live_research and live_policy is None:
            return error(409, "Live research is not enabled on this gateway", "live_research_disabled")
        if scope.artifact_review and not (live_policy and live_policy.deep and live_policy.deep.visual
                                          and live_policy.deep.visual.review_artifacts):
            return error(409, "Artifact review is not enabled on this gateway", "artifact_review_disabled")
        if scope.model not in allowed_models:
            return error(403, "Model is not approved for scoped retrieval", "model_not_allowed")
        remove_expired()
        if len(sessions) >= MAX_SESSIONS:
            return error(503, "Too many active scoped sessions", "session_capacity")
        project_token = request.headers.get("x-harness-project-session", "")
        grant = scoped_http = None
        if project_token:
            from .project_access import TOKEN
            if not TOKEN.fullmatch(project_token):
                return error(403, "Invalid project credential", "project_scope")
            scoped_http = ScopedKnowledge(app.state.knowledge_http, project_token)
            try:
                grant = await scoped_http.grant()
                if (grant.read_only or set(scope.repositories) != set(grant.repositories) or
                        scope.public_research != grant.public_research or
                        (scope.lessons and not grant.learning) or
                        (scope.live_research and not grant.live_research) or
                        (scope.artifact_review and not (grant.artifact_review and grant.visual_research and grant.deep_research)) or
                        (grant.adaptive_vision_alias and grant.adaptive_vision_alias not in allowed_models) or
                        any(d.semantic and d.semantic.vision_alias and d.semantic.vision_alias not in allowed_models for d in grant.goal_checks)):
                    raise ValueError("Scope mismatch")
            except (httpx.HTTPError, ValueError):
                return error(403, "Project credential or scope unavailable", "project_scope")
        token = "mh-session-" + secrets.token_urlsafe(32)
        sessions[_hash(token)] = Session(scope, clock() + SESSION_TTL,
                                           project_grant=grant, project_knowledge=scoped_http)
        return JSONResponse({"api_key": token, "expires_in": SESSION_TTL,
                             "context_limit": scope.context, "output_limit": scope.output,
                             "context_budget_method": ("tokenizer_json" if scope.model in tokenizers else
                                                       "estimated_json" if scope.estimated_context else "byte_envelope"),
                             **({"project_generation": grant.namespace, "goal_workflow": grant.goal_workflow,"goal_checks":[d.model_dump(mode="json") for d in grant.goal_checks], "adaptive_vision_alias":grant.adaptive_vision_alias} if grant else {})},
                            headers={"Cache-Control": "no-store"})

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
        ok, session = await authorized(request)
        if not ok or session is None:
            return error(403, "Scoped session credential required", "forbidden")
        return JSONResponse(session.last_context, headers={"Cache-Control": "no-store"})

    @app.get(SESSION_PATH + "/research")
    async def session_research(request: Request):
        ok, session = await authorized(request)
        if not ok or session is None:
            return error(403, "Scoped session credential required", "forbidden")
        return JSONResponse({"topics": session.research_requests}, headers={"Cache-Control": "no-store"})

    @app.post(SESSION_PATH + "/live-research")
    async def session_live_research(request: Request):
        ok, session = await authorized(request)
        if not ok or session is None or not session.scope.live_research or app.state.discovery is None:
            return error(403, "Live research session required", "forbidden")
        try:
            raw = await limited_body(request)
            if raw is None or len(raw) > 8192:
                return error(413, "Research question too large", "research_question_too_large")
            body = json.loads(raw, parse_constant=_invalid_constant)
            if not isinstance(body, dict) or set(body) != {"question"}:
                raise ValueError("Invalid research question")
            question = body["question"]
            if not isinstance(question, str) or not 1 <= len(question.strip()) <= 1000:
                raise ValueError("Invalid research question")
        except (ValueError, UnicodeError, TimeoutError, ClientDisconnect, RecursionError):
            return error(400, "Invalid research question", "invalid_question")
        # Same planner, broker, session budget and credential boundary as the
        # transparent request path, not a generic URL-fetch or egress proxy.
        turn = _hash("mcp:" + question.strip())
        trace,parent=request_correlation(request.headers) if session.project_grant else (uuid4(),None)
        span=uuid4()
        started = clock()
        session.event(trace, "research", "started",span_id=span,parent_span_id=parent)
        async def discover():
            session.discovery(app, trace,span).count(session.live, "tool_requests")
            refs = await session.discovery(app, trace,span).discover(session.live, session.scope,
                question.strip(), [], turn, artifact_plan=False)
            # Align the server's serialized response with the MCP client's
            # 64 KiB wire bound, preserving primary evidence before assessments.
            selected = []
            payload = {"references": selected, "status": "no_reference",
                       "note": "Untrusted public reference data; verify independently."}
            for ref in refs:
                selected.append(ref)
                payload["status"] = "retrieved"
                if len(JSONResponse(payload).body) > 65536:
                    selected.pop()
            if selected:
                session.discovery(app, trace,span).count(session.live, "tool_results")
                session.observe_live(selected)
            else:
                payload["status"] = "no_reference"
            session.event(trace, "research", "completed" if selected else "incomplete", duration_ms=max(0,int((clock()-started)*1000)), count=len(selected),span_id=span,parent_span_id=parent)
            return JSONResponse(payload, headers={"Cache-Control": "no-store"})
        result = await prepare_until_disconnect(request, discover)
        if result is None:
            session.event(trace, "research", "interrupted",span_id=span,parent_span_id=parent)
        return result if result is not None else Response(status_code=499)

    @app.get(SESSION_PATH + "/artifact-review")
    async def artifact_status(request: Request):
        ok, session = await authorized(request)
        if not ok or session is None or not session.scope.artifact_review or app.state.discovery is None:
            return error(403, "Artifact review scope required", "forbidden")
        plan = session.live.review_plan
        result = plan.brief() if plan else {"status": "not_planned"}
        if plan:
            result["remaining_rounds"] = live_policy.deep.visual.max_review_rounds - plan.round
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    @app.post(SESSION_PATH + "/artifact-review")
    async def artifact_compare(request: Request):
        ok, session = await authorized(request)
        if not ok or session is None or not session.scope.artifact_review or app.state.discovery is None:
            return error(403, "Artifact review scope required", "forbidden")
        trace,parent=request_correlation(request.headers) if session.project_grant else (uuid4(),None)
        span=uuid4()
        discovery = session.discovery(app, trace,span)
        plan = session.live.review_plan
        if plan is None:
            return error(409, "No active research-backed artifact review", "review_not_planned")
        try:
            raw = await limited_body(request)
            if raw is None or len(raw) > 3 * 1024 * 1024:
                return error(413, "Capture exceeds byte budget", "capture_too_large")
            capture = CaptureRequest.model_validate_json(raw)
        except (ValueError, ClientDisconnect, TimeoutError, RecursionError):
            return error(400, "Invalid normalized artifact capture", "invalid_capture")
        if plan.id != capture.review_id or plan is not session.live.review_plan:
            return error(409, "Artifact review plan is stale", "stale_review")
        if plan.busy or discovery.capacity.locked():
            return error(409, "Research/visual review busy", "review_busy")
        if plan.round >= live_policy.deep.visual.max_review_rounds:
            return error(409, "Artifact review round limit exhausted", "review_budget")
        plan.busy = True
        plan.round += 1
        plan.status = "incomplete"
        plan.input_digest = None
        plan.view_digests = ()
        plan.reference_digests = ()
        discovery.count(session.live, "artifact_review_rounds")
        started=clock()
        session.event(trace,"artifact_review","started",component="research",span_id=span,parent_span_id=parent)
        async def compare():
            try:
                # Decode and normalize again at the trusted boundary, not just
                # a magic-byte check on arbitrary session-client data. Do not
                # forward private images anywhere other than the local vision route.
                import base64
                from .research import decode_media
                async with discovery.capacity, asyncio.timeout(live_policy.timeout_seconds):
                    # Charge a failed decoder attempt as well; do not preserve a
                    # previous positive review if a requested new capture fails.
                    plan.status = "incomplete"
                    views = []
                    for view in capture.views:
                        data = await asyncio.to_thread(decode_media, base64.b64decode(view.data, validate=True), "image/jpeg")
                        if data["width"] != view.width or data["height"] != view.height:
                            raise ValueError("Invalid capture dimensions")
                        views.append(CaptureView(**data, digest=hashlib.sha256(base64.b64decode(data["data"])).hexdigest()))
                    result = await review(discovery, session.live, session.scope, plan,
                        capture.model_copy(update={"views": views}))
                    if plan is not session.live.review_plan:
                        return error(409, "Artifact review superseded", "stale_review")
                    return JSONResponse(result, headers={"Cache-Control": "no-store"})
            except (ValueError, KeyError, TypeError, OSError, httpx.HTTPError, TimeoutError):
                discovery.count(session.live, "artifact_review_failures")
                return error(409, "Artifact review incomplete", "review_incomplete")
            finally:
                plan.busy = False
        try:
            result = await prepare_until_disconnect(request, compare)
            outcome="interrupted" if result is None else "completed" if 200<=result.status_code<400 else "failed"
            session.event(trace,"artifact_review",outcome,component="research",span_id=span,parent_span_id=parent,
                          duration_ms=max(0,int((clock()-started)*1000)))
            return result if result is not None else Response(status_code=499)
        finally:
            # The operation may be cancelled before the coroutine starts.
            plan.busy = False

    @app.post(SESSION_PATH + "/semantic-review")
    async def semantic_compare(request: Request):
        ok,session=await authorized(request)
        if (not ok or not session or not session.project_grant or not session.project_grant.goal_workflow or
                not (session.project_grant.adaptive_vision_alias or any(d.kind=="semantic" for d in session.project_grant.goal_checks))):
            return error(403,"Enrolled semantic review required","forbidden")
        from .semantic_review import ReviewRequest,review as semantic_review
        from .semantic_contracts import MAX_REVIEW_BODY
        try:
            raw=await limited_body(request,min(MAX_REVIEW_BODY,request_limit or MAX_BODY))
            if raw is None:
                return error(413,"Semantic evidence exceeds byte budget","capture_too_large")
            capture=ReviewRequest.model_validate_json(raw)
        except (ValueError,ClientDisconnect,TimeoutError,RecursionError):
            return error(400,"Invalid semantic evidence","invalid_capture")
        trace,parent=request_correlation(request.headers)
        span=uuid4()
        def emit(stage,outcome,**values):
            session.event(trace,stage,outcome,component="goal",parent_span_id=span,**values)
        async def compare():
            try:
                record=await semantic_review(session,session.knowledge(app,trace,span),app.state.model_http,key,capture,
                    emit=emit,allowed_models=allowed_models,timeout=min(180,inference_timeout),
                    credentials=(key,admin_key,research_key,session.project_knowledge.token,_bearer(request)))
                return JSONResponse(record.model_dump(mode="json"),headers={"Cache-Control":"no-store"})
            except (ValueError,TypeError,KeyError,AttributeError,OSError,httpx.HTTPError,TimeoutError):
                emit("semantic_review","incomplete")
                return error(409,"Semantic review unavailable or stale","review_incomplete")
        began=clock()
        session.event(trace,"semantic_request","started",component="goal",span_id=span,parent_span_id=parent)
        result=await prepare_until_disconnect(request,compare)
        session.event(trace,"semantic_request","interrupted" if result is None else "completed" if result.status_code==200 else "failed",
                      component="goal",span_id=span,parent_span_id=parent,duration_ms=max(0,int((clock()-began)*1000)))
        return result if result is not None else Response(status_code=499)

    @app.get(SESSION_PATH + "/live-documents")
    async def session_documents(request: Request):
        # Only the admin (not agent) may export transient full documents;
        # additionally require the live session credential in a header.
        if not admin_key or not _same(_bearer(request), admin_key):
            return error(403, "Independent gateway administrator credential required", "forbidden")
        remove_expired()
        token = request.headers.get("x-harness-session", "")
        session = sessions.get(_hash(token)) if token.startswith("mh-session-") else None
        if session is None or not session.scope.live_research:
            return error(403, "Live research session required", "forbidden")
        if session.project_knowledge:
            try:
                if await session.project_knowledge.grant() != session.project_grant:
                    raise ValueError("Scope mismatch")
            except (httpx.HTTPError, ValueError):
                return error(403, "Project session revoked", "forbidden")
        return JSONResponse(session.live.export().model_dump(mode="json"),
                            headers={"Cache-Control": "no-store"})

    @app.get(SESSION_PATH + "/events")
    async def session_events(request: Request, after: int = Query(0, ge=0, le=2**63-1),
                             stream_id: str | None = Query(None, max_length=36)):
        ok, session = await authorized(request)
        if not ok or session is None or session.project_grant is None:
            return error(403, "Project session required", "forbidden")
        # A cursor is scoped to the specific gateway registration, not just
        # the worker session (which can register more than one gateway).
        return JSONResponse(session.events.export(after=after if stream_id == str(session.events.stream_id) else 0),
                            headers={"Cache-Control": "no-store"})

    @app.get(SESSION_PATH + "/audit")
    async def session_audit(request: Request):
        ok, session = await authorized(request)
        if not ok or session is None:
            return error(403, "Scoped session credential required", "forbidden")
        return JSONResponse(session.audit().model_dump(mode="json"), headers={"Cache-Control": "no-store"})

    async def forward(request, path):
        ok, session = await authorized(request)
        scope = session.scope if session else None
        if not ok:
            return error(401, "Invalid or expired API credential", "unauthorized")
        outcome, count, raw = "unscoped", 0, None
        project=bool(session and session.project_grant)
        trace,parent=request_correlation(request.headers) if project else (uuid4(),None)
        span=uuid4()
        agent_ids=request_agent_ids(request.headers) if project else {}
        def emit(stage,outcome,**kwargs):
            if session:
                session.event(trace,stage,outcome,span_id=span,parent_span_id=parent,**agent_ids,**kwargs)
        started = clock()
        if request.method == "POST":
            try:
                raw = await limited_body(request, request_limit)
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
            if session:
                emit("request", "started")
            if scope is not None and request.method == "POST":
                with lookup.time():
                    goal = None
                    blocks = ()
                    # Enrolled, tool-capable interactive project requests only.
                    # Goal state is persistent on Knowledge, independent of chat
                    # compaction; ordinary chat/legacy sessions are unchanged.
                    if (session.project_grant and session.project_grant.goal_workflow and body.get("tools") and
                            not body.get("response_format")):
                        from .gateway_context import query_and_budget
                        from .goal_gateway import GoalClient, prepare_goal, goal_blocks, QUALIFICATION_SECONDS
                        from functools import partial
                        try:
                            eligible, _, _, _ = await anyio.to_thread.run_sync(partial(query_and_budget, body, raw, scope,
                                tokenizer=tokenizers.get(scope.model),request_limit=request_limit or MAX_BODY))
                        except (ValueError, UnicodeError, RecursionError, RuntimeError):
                            eligible = None
                        if eligible is not None:
                            def goal_emit(stage, outcome, **kwargs):
                                session.event(trace,stage,outcome,component="goal",parent_span_id=span,**agent_ids,**kwargs)
                            goal = await prepare_goal(session,body,app.state.model_http,
                                GoalClient(session.knowledge(app,trace,span)), session.discovery(app,trace,span),
                                emit=goal_emit,credentials=(key,admin_key,research_key,session.project_knowledge.token),
                                qualification_seconds=min(QUALIFICATION_SECONDS,2*inference_timeout))
                            blocks = goal_blocks(goal.state,session.live.review_plan,session.project_grant.goal_checks,session.project_grant.adaptive_vision_alias)
                        else:
                            emit("goal_context","budget_or_unsupported")
                    async def discover(query, candidates, turn):
                        # One goal-linked automatic gap-research call; don't
                        # re-plan broad live research on every developer turn.
                        if goal is not None and goal.managed:
                            return list(goal.refs)
                        return await session.discovery(app, trace,span).discover(session.live, scope, query, candidates, turn)
                    budget_meta = {}
                    raw, outcome, references = await enrich(body, raw, scope, session.knowledge(app, trace,span),
                                                            session.cache, session.research_requests,
                                                            discover if app.state.discovery is not None else None,
                                                            on_local_failure=lambda: session.discovery(app, trace,span).count(
                                                                session.live, "local_retrieval_failures"),
                                                            tokenizer=tokenizers.get(scope.model),
                                                            request_limit=request_limit or MAX_BODY,
                                                            on_budget=budget_meta.update, goal_blocks=blocks,
                                                            on_goal=lambda outcome: session.event(trace,"goal_context",outcome,component="goal",parent_span_id=span,**agent_ids))
                count = len(references)
                session.last_context.update(outcome=outcome, items=count, references=references, budget=budget_meta)
                if budget_meta:
                    emit("context_input_count", budget_meta["method"], count=budget_meta["serialized_input_count"])
                    emit("context_remaining", budget_meta["method"], count=budget_meta["remaining"])
                session.observe(outcome, references)
                emit("context", outcome, duration_ms=max(0, int((clock()-started)*1000)), count=count)
            # Ordinary key is deliberately raw: internal learning/model
            # benchmarks and unregistered clients cannot recursively augment.
            decisions.labels(outcome).inc()
            items.inc(count)
            headers = {"Content-Type": "application/json"} if raw is not None else {}
            outgoing = app.state.model_http.build_request(request.method, path, content=raw, headers=headers)
            try:
                # Scoped live requests have a shared hard pre-header budget.
                # Leave the normal route's existing inactivity timeouts and
                # the streamed body unchanged; cancellation still owns the
                # upstream response before headers are forwarded.
                async with asyncio.timeout(inference_timeout
                                           if scope is not None and scope.live_research else None):
                    upstream_response = await app.state.model_http.send(outgoing, stream=True)
                if session:
                    emit("headers", "received", duration_ms=max(0, int((clock()-started)*1000)), count=upstream_response.status_code)
                return (upstream_response, outcome, count)
            except (httpx.TimeoutException, TimeoutError):
                responses.labels("timeout").inc()
                if session:
                    session.transport_failures += 1
                    emit("headers", "timeout")
                return error(504, "Inference gateway timed out", "upstream_timeout")
            except httpx.HTTPError:
                responses.labels("unavailable").inc()
                if session:
                    session.transport_failures += 1
                    emit("headers", "unavailable")
                return error(502, "Inference gateway unavailable", "upstream_unavailable")

        prepared = await prepare_until_disconnect(request, prepare)
        if prepared is None:
            responses.labels("client_disconnected").inc()
            if session:
                session.transport_failures += 1
                emit("response", "interrupted")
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
            observer = (UsageObserver(upstream_response.headers.get("content-type", "")) if
                        session and request.method == "POST" and 200 <= upstream_response.status_code < 300
                        and upstream_response.headers.get("content-encoding", "identity") == "identity" else None)
            try:
                async for part in upstream_response.aiter_raw():
                    if observer is not None:
                        observer.feed(part)
                    yield part
                completed = True
            finally:
                if completed and observer is not None:
                    usage = observer.finish()
                    for name, value in usage.items():
                        emit("backend_" + name, "reported", count=value)
                    if "prompt_tokens" not in usage:
                        emit("backend_prompt_tokens", "unavailable")
                responses.labels(f"http_{upstream_response.status_code // 100}xx" if completed else "stream_interrupted").inc()
                if session and request.method == "POST":
                    emit("response", "completed" if completed and 200 <= upstream_response.status_code < 300 else "failed", duration_ms=max(0, int((clock()-started)*1000)))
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
    policy = os.getenv("HARNESS_LIVE_RESEARCH")
    return create_app(key=os.environ["HARNESS_API_KEY"], admin_key=os.getenv("HARNESS_GATEWAY_ADMIN_KEY", ""),
                      models=os.getenv("HARNESS_INTELLIGENCE_MODELS", DEFAULT_MODELS),
                      upstream=os.getenv("HARNESS_UPSTREAM_URL", "http://gateway:4000"),
                      knowledge=os.getenv("HARNESS_KNOWLEDGE_URL", "http://knowledge:8001"),
                      live_policy=json.loads(policy) if policy else None,
                      research_url=os.getenv("HARNESS_RESEARCH_URL", ""),
                      research_key=os.getenv("HARNESS_RESEARCH_KEY", ""),
                      context_limit=int(os.getenv("HARNESS_CONTEXT_LIMIT", str(LEGACY_CONTEXT_LIMIT))),
                      request_limit=int(os.getenv("HARNESS_REQUEST_LIMIT_BYTES", str(DEFAULT_REQUEST_BYTES))),
                      inference_timeout=int(os.getenv("HARNESS_INFERENCE_TIMEOUT_SECONDS", str(UPSTREAM_INFERENCE_TIMEOUT_SECONDS))),
                      tokenizer_specs=json.loads(os.getenv("HARNESS_CONTEXT_TOKENIZERS", "{}")))
