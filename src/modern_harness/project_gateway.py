"""Narrow bearer-bound view of the existing Knowledge HTTP client.

The gateway's privileged client is never mutated. Concurrent project requests
(including deep research's indexed public evidence) cannot change its bearer.
"""
from copy import copy
from contextlib import asynccontextmanager
import time
from dataclasses import dataclass, field, replace
from uuid import UUID,uuid4
from collections.abc import Callable

import httpx
from .project_namespace import ProjectGrant


@dataclass(frozen=True)
class ScopedKnowledge:
    http: httpx.AsyncClient
    token: str = field(repr=False)

    trace_id: UUID | None = None
    parent_span_id: UUID | None = None

    def traced(self, trace,parent=None):
        return replace(self, trace_id=trace,parent_span_id=parent)

    def headers(self):
        result = {"Authorization": "Bearer " + self.token}
        if self.trace_id is not None:
            result["X-Harness-Trace"] = str(self.trace_id)
        if self.parent_span_id is not None:
            result["X-Harness-Parent-Span"]=str(self.parent_span_id)
        return result

    def get(self, endpoint, **kwargs):
        return self.http.get(endpoint, headers=self.headers(), **kwargs)

    def post(self, endpoint, *, reviewer_proof=None, **kwargs):
        headers=self.headers()
        if reviewer_proof is not None:
            headers["X-Harness-Goal-Review-Proof"]=reviewer_proof
        return self.http.post(endpoint, headers=headers, **kwargs)

    def stream(self, method, endpoint, **kwargs):
        return self.http.stream(method, endpoint, headers=self.headers(), **kwargs)

    async def grant(self):
        r = await self.get("/internal/projects/scope", timeout=5)
        r.raise_for_status()
        return ProjectGrant.model_validate(r.json())

    def discovery(self, original, grant=None):
        if original is None:
            return None
        scoped = copy(original)
        scoped.knowledge = self
        scoped.credentials = (*original.credentials, self.token)
        if grant is not None:
            scoped.policy = original.policy.model_copy(deep=True)
            if not grant.deep_research:
                scoped.policy.deep = None
                scoped.policy.timeout_seconds = min(scoped.policy.timeout_seconds,90)
            if scoped.policy.deep and not grant.visual_research:
                scoped.policy.deep.visual = None
            if scoped.policy.deep and scoped.policy.deep.visual and not grant.artifact_review:
                scoped.policy.deep.visual.review_artifacts = False
        # Keep the existing process-wide research capacity/semaphore shared.
        return scoped

@dataclass(frozen=True)
class ResearchTraceHTTP:
    """Trace only fixed research HTTP operations, including body streaming."""
    http: httpx.AsyncClient
    emit: Callable

    @asynccontextmanager
    async def stream(self, method, endpoint, **kwargs):
        stages = {"/search": "search", "/fetch": "fetch", "/search-images":"search_images",
                  "/fetch-image":"fetch_image", "/v1/chat/completions":"model"}
        stage = "research_http_" + stages[endpoint]
        started = time.monotonic()
        span=uuid4()
        self.emit(stage,"started",span_id=span)
        outcome = "failed"
        try:
            async with self.http.stream(method,endpoint,**kwargs) as result:
                yield result
                outcome = "completed" if result.is_success else "failed"
        finally:
            self.emit(stage,outcome,span_id=span,duration_ms=int((time.monotonic()-started)*1000))
