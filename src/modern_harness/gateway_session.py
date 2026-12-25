"""Host-only registration of the selected workspace for transparent retrieval."""
from contextlib import contextmanager
import os
import re
import sys

import httpx

from .credentials import load_key
from .gateway_context import Scope
from .repository import identity


@contextmanager
def model_session(cfg, selection, cache, *, enabled=True, transport=None):
    if not cfg.server.intelligence or not enabled:
        yield os.environ["HARNESS_API_KEY"]
        return
    load_key("HARNESS_GATEWAY_ADMIN_KEY")
    admin = os.environ["HARNESS_GATEWAY_ADMIN_KEY"]
    if admin == os.environ["HARNESS_API_KEY"]:
        raise ValueError("Gateway administrator key must be independent of HARNESS_API_KEY")
    # Identity uses the same cache as the sandboxed MCP/ingest. Send UUIDs only,
    # never checkout paths or credentials from the project. Primary first.
    ordered = sorted(selection.checkouts, key=lambda checkout: checkout.name != selection.primary)
    scope = Scope(repositories=tuple(identity(checkout.root, cache / "identity")["repository_id"]
                                     for checkout in ordered),
                  model=cfg.server.model, context=cfg.agent.context, output=cfg.agent.output,
                  lessons=cfg.intelligence.learning, public_research=cfg.intelligence.public_research)
    url = cfg.server.gateway.removesuffix("/v1") + "/internal/intelligence/session"
    with httpx.Client(timeout=10, trust_env=False, follow_redirects=False, transport=transport) as http:
        try:
            response = http.post(url, headers={"Authorization": "Bearer " + admin}, json=scope.model_dump(mode="json"))
            response.raise_for_status()
            token = response.json()["api_key"]
            if not isinstance(token, str) or re.fullmatch(r"mh-session-[a-zA-Z0-9_-]{43}", token) is None:
                raise ValueError("Invalid scoped credential")
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            raise RuntimeError("Cannot register the intelligence session; check gateway deployment and administrator key") from None
        try:
            yield token
        finally:
            try:
                response = http.delete(url, headers={"Authorization": "Bearer " + token})
                response.raise_for_status()
            except httpx.HTTPError:
                print("Warning: intelligence session revocation failed; credential expires automatically.", file=sys.stderr)


def gateway_check(cfg, selection, cache, query, *, idle_confirmed=False, transport=None):
    """One explicit real inference request; no agent tool calls or writes."""
    if not cfg.server.intelligence:
        raise ValueError("Set server.intelligence = true first")
    if not idle_confirmed:
        raise ValueError("Gateway check requires --idle-confirmed")
    if not query.strip() or len(query) > 4000:
        raise ValueError("Use a nonempty query of at most 4000 characters")
    load_key("HARNESS_API_KEY")
    with model_session(cfg, selection, cache, transport=transport) as token:
        with httpx.Client(timeout=180, trust_env=False, follow_redirects=False, transport=transport) as http:
            response = http.post(cfg.server.gateway + "/chat/completions",
                                 headers={"Authorization": "Bearer " + token},
                                 json={"model": cfg.server.model,
                                       "messages": [{"role": "user", "content": query}],
                                       "stream": False, "max_tokens": 64})
            response.raise_for_status()
            body = response.json()
            choices = body.get("choices")
            if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
                raise ValueError("Invalid inference response")
            outcome = response.headers.get("X-Harness-Context")
            count = int(response.headers.get("X-Harness-Context-Items", "0"))
            provenance = http.get(cfg.server.gateway.removesuffix("/v1") + "/internal/intelligence/session/context",
                                  headers={"Authorization": "Bearer " + token})
            provenance.raise_for_status()
            report = provenance.json()
            references = report.get("references")
            consistent = (report.get("outcome") == outcome and report.get("items") == count
                          and isinstance(references, list) and len(references) == count)
            return {"model": cfg.server.model, "context": outcome, "items": count,
                    "references": references if consistent else [],
                    "finish_reason": choices[0].get("finish_reason"),
                    "usage": body.get("usage"), "verified": consistent and outcome == "enriched" and count > 0
                    and choices[0].get("finish_reason") in ("stop", "length")}
