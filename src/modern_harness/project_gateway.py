"""Narrow bearer-bound view of the existing Knowledge HTTP client.

The gateway's privileged client is never mutated. Concurrent project requests
(including deep research's indexed public evidence) cannot change its bearer.
"""
from copy import copy
from dataclasses import dataclass, field

import httpx
from .project_namespace import ProjectGrant


@dataclass(frozen=True)
class ScopedKnowledge:
    http: httpx.AsyncClient
    token: str = field(repr=False)

    def get(self, endpoint, **kwargs):
        return self.http.get(endpoint, headers={"Authorization": "Bearer " + self.token}, **kwargs)

    def post(self, endpoint, **kwargs):
        return self.http.post(endpoint, headers={"Authorization": "Bearer " + self.token}, **kwargs)

    def stream(self, method, endpoint, **kwargs):
        return self.http.stream(method, endpoint, headers={"Authorization": "Bearer " + self.token}, **kwargs)

    async def grant(self):
        r = await self.get("/internal/projects/scope", timeout=5)
        r.raise_for_status()
        return ProjectGrant.model_validate(r.json())

    def discovery(self, original):
        if original is None:
            return None
        scoped = copy(original)
        scoped.knowledge = self
        scoped.credentials = (*original.credentials, self.token)
        # Keep the existing process-wide research capacity/semaphore shared.
        return scoped
