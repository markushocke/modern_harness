"""Host-only registration of the selected workspace for transparent retrieval."""
from contextlib import contextmanager
import os
import re
import sys

import httpx

from .credentials import load_key
from .gateway_context import MAX_AUTO_TOPICS, ResearchTrigger, Scope
from .repository import identity
from .lifecycle_config import selected_live_policy, selected_visual_capture
from .gateway_timeouts import live_response_timeout_seconds
from .context_limits import LEGACY_CONTEXT_LIMIT, DEFAULT_INFERENCE_TIMEOUT


def session_live_policy(cfg, selection, *, enabled=True, checkpoint=False, live_probe=False):
    """The same live permission decision for registration and client config."""
    if not cfg.server.intelligence or not enabled or not (checkpoint or live_probe):
        return None
    return selected_live_policy(cfg.intelligence.lifecycle, selection)


@contextmanager
def model_session(cfg, selection, cache, *, enabled=True, checkpoint_id=None, transport=None, audit_callback=None, live_probe=False):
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
    lifecycle = cfg.intelligence.lifecycle
    topics = tuple(ResearchTrigger(id=topic.id, terms=tuple(topic.gateway_triggers))
                   for topic in lifecycle.research.topics if topic.gateway_triggers
                   ) if checkpoint_id and lifecycle.enabled and lifecycle.research else ()
    live = session_live_policy(cfg, selection, enabled=enabled,
                               checkpoint=bool(checkpoint_id), live_probe=live_probe)
    if live_probe and live is None:
        raise ValueError("Live research is disabled for this deployment or workspace")
    scope = Scope(repositories=tuple(identity(checkout.root, cache / "identity")["repository_id"]
                                     for checkout in ordered),
                  model=cfg.server.model, context=cfg.agent.context, output=cfg.agent.output,
                  lessons=cfg.intelligence.learning, public_research=cfg.intelligence.public_research,
                  research_topics=topics, live_research=live is not None,
                  estimated_context=(cfg.agent.context > LEGACY_CONTEXT_LIMIT or os.environ["HARNESS_API_KEY"].startswith("mh-project-")),
                  artifact_review=bool(checkpoint_id and not live_probe and selected_visual_capture(lifecycle, selection)))
    url = cfg.server.gateway.removesuffix("/v1") + "/internal/intelligence/session"
    with httpx.Client(timeout=10, trust_env=False, follow_redirects=False, transport=transport) as http:
        try:
            headers = {"Authorization": "Bearer " + admin}
            if os.environ["HARNESS_API_KEY"].startswith("mh-project-"):
                headers["X-Harness-Project-Session"] = os.environ["HARNESS_API_KEY"]
            response = http.post(url, headers=headers, json=scope.model_dump(mode="json"))
            response.raise_for_status()
            payload = response.json()
            token = payload["api_key"]
            if not isinstance(token, str) or re.fullmatch(r"mh-session-[a-zA-Z0-9_-]{43}", token) is None:
                raise ValueError("Invalid scoped credential")
            expected = os.environ.get("HARNESS_PROJECT_GENERATION")
            checks=[]
            adaptive_alias=None
            if os.getenv("HARNESS_PROJECT_CHECKS"):
                from .iteration_checks import ResolvedPolicy
                policy=ResolvedPolicy.model_validate_json(os.environ["HARNESS_PROJECT_CHECKS"])
                checks=[d.model_dump(mode="json") for d in policy.descriptors]
                adaptive_alias=policy.adaptive.alias if policy.adaptive else None
            if (("X-Harness-Project-Session" in headers and
                    (not expected or payload.get("project_generation") != expected or
                     (os.getenv("HARNESS_PROJECT_GOAL_WORKFLOW") == "1" and payload.get("goal_workflow") is not True)
                     or (checks and payload.get("goal_checks")!=checks)
                     or payload.get("adaptive_vision_alias")!=adaptive_alias)) or
                    (cfg.agent.context > LEGACY_CONTEXT_LIMIT and (
                     payload.get("context_limit") != cfg.agent.context or payload.get("output_limit") != cfg.agent.output))):
                # Do not keep a valid but incorrectly acknowledged credential.
                try:
                    http.delete(url, headers={"Authorization": "Bearer " + token}).raise_for_status()
                except httpx.HTTPError:
                    print("Warning: mismatched gateway session revocation failed.", file=sys.stderr)
                raise ValueError("Gateway did not acknowledge the exact scope or context limits")
        except httpx.HTTPStatusError as exc:
            code = exc.response.status_code
            if code == 409:
                try:
                    reason = exc.response.json().get("error", {}).get("code")
                except (ValueError, AttributeError):
                    reason = None
                if reason == "context_limit":
                    raise RuntimeError("Gateway context ceiling is lower than agent.context; redeploy consistent inference.context_limit") from None
            raise RuntimeError(f"Cannot register intelligence session (HTTP {code}); check gateway deployment and administrator key") from None
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            raise RuntimeError("Cannot register the intelligence session; check gateway deployment, context limits and administrator key") from None
        research_export, audit, retention, public_candidates = None, None, {}, ()
        collector = None
        try:
            if "X-Harness-Project-Session" in headers:
                from .project_runtime import GatewayCollector
                collector = GatewayCollector(http, url, token)
                collector.__enter__()
            yield token
            # A normal agent return (including a reported failure) hands
            # only validated topic IDs to the existing host lifecycle queue.
            # No egress here; the lifecycle owns research policy and timing.
            if topics:
                try:
                    from .task_checkpoint import record_topic, topic_path
                    result = http.get(url + "/research", headers={"Authorization": "Bearer " + token})
                    result.raise_for_status()
                    proposed = result.json()["topics"]
                    allowed = {topic.id for topic in topics}
                    if (not isinstance(proposed, list) or len(proposed) > MAX_AUTO_TOPICS or
                            any(not isinstance(topic, str) or topic not in allowed for topic in proposed)):
                        raise ValueError("Unapproved gateway topic")
                    path = topic_path(cache, checkpoint_id)
                    # Preserve explicit MCP-queued topics as well.
                    all_allowed = {topic.id for topic in lifecycle.research.topics}
                    for topic in proposed:
                        record_topic(path, all_allowed, topic)
                except (httpx.HTTPError, ValueError, KeyError, TypeError, OSError):
                    print("Warning: gateway research hints could not be collected; no free-form query was sent.", file=sys.stderr)
            if live and live.retain and not live_probe:
                try:
                    from .lifecycle_research import collect_live_documents
                    research_export = collect_live_documents(http, url, admin, token, live)
                except (httpx.HTTPError, ValueError, OSError, TypeError, KeyError):
                    retention["retention_failures"] = 1
                    print("Warning: live public documents could not be collected.", file=sys.stderr)
        finally:
            if collector is not None:
                try:
                    collector.__exit__(None, None, None)
                except Exception:
                    print("Warning: project event export incomplete.", file=sys.stderr)
            if audit_callback is not None:
                try:
                    from .outcomes import GatewayAudit
                    result = http.get(url + "/audit", headers={"Authorization": "Bearer " + token})
                    result.raise_for_status()
                    audit = GatewayAudit.model_validate(result.json())
                    from .contracts import PUBLIC_RESEARCH_ID
                    if audit.artifact_review and not scope.artifact_review:
                        raise ValueError("Unexpected visual review outside registered scope")
                    if any(ref.repository_id not in scope.repositories and not (
                            scope.public_research and scope.lessons and str(ref.repository_id) == PUBLIC_RESEARCH_ID)
                           for ref in audit.lesson_references):
                        raise ValueError("Audit contains a reference outside the registered scope")

                except (httpx.HTTPError, ValueError, OSError):
                    audit = None
                    print("Warning: gateway session audit unavailable.", file=sys.stderr)
            try:
                response = http.delete(url, headers={"Authorization": "Bearer " + token})
                response.raise_for_status()
            except httpx.HTTPError:
                print("Warning: intelligence session revocation failed; credential expires automatically.", file=sys.stderr)
            # No privileged callback or import keeps the agent session alive.
            if live and research_export is not None:
                from .lifecycle_research import retain_live_documents
                retained = retain_live_documents(cfg, research_export, live.retain, transport=transport)
                retention.update(retained.counts)
                public_candidates = tuple(sorted(retained.candidate_ids))
            if audit is not None and audit_callback is not None:
                try:
                    from .outcomes import GatewayAudit
                    value = audit.model_dump(mode="json")
                    for k in ("retained", "retention_failures", "retained_findings", "finding_retention_failures"):
                        value["live_research"].pop(k, None)
                    value["live_research"].update(retention)
                    value["public_candidates"] = public_candidates
                    audit_callback(GatewayAudit.model_validate(value).model_dump(mode="json"))
                except (ValueError, OSError):
                    print("Warning: gateway session audit could not be recorded.", file=sys.stderr)


def gateway_check(cfg, selection, cache, query, *, idle_confirmed=False, transport=None, live_research=False):
    """One explicit real inference request; no agent tool calls or writes."""
    if not cfg.server.intelligence:
        raise ValueError("Set gateway.intelligence = true first")
    if not idle_confirmed:
        raise ValueError("Gateway check requires --idle-confirmed")
    if not query.strip() or len(query) > 4000:
        raise ValueError("Use a nonempty query of at most 4000 characters")
    load_key("HARNESS_API_KEY")
    with model_session(cfg, selection, cache, transport=transport, live_probe=live_research) as token:
        live = session_live_policy(cfg, selection, live_probe=live_research)
        timeout = 180
        if live or cfg.agent.context > LEGACY_CONTEXT_LIMIT or cfg.inference.request_timeout_seconds != DEFAULT_INFERENCE_TIMEOUT:
            timeout = live_response_timeout_seconds(live.timeout_seconds if live else 0,
                                                    cfg.inference.request_timeout_seconds)
        with httpx.Client(timeout=timeout, trust_env=False, follow_redirects=False, transport=transport) as http:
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
            research, reports = {}, []
            if live_research:
                audit = http.get(cfg.server.gateway.removesuffix("/v1") + "/internal/intelligence/session/audit",
                                 headers={"Authorization": "Bearer " + token})
                audit.raise_for_status()
                from .outcomes import GatewayAudit
                checked = GatewayAudit.model_validate(audit.json()).model_dump(mode="json")
                research, reports = checked["live_research"], checked["deep_reports"]
            return {"model": cfg.server.model, "context": outcome, "items": count,
                    **({"live_research": research, "deep_reports": reports} if live_research else {}),
                    "references": references if consistent else [],
                    "finish_reason": choices[0].get("finish_reason"),
                    "usage": body.get("usage"), "verified": consistent and outcome == "enriched" and count > 0
                    and choices[0].get("finish_reason") in ("stop", "length")
                    and (not live_research or any(ref.get("kind") == "live_public_reference" for ref in references)
                         or (research.get("deep_indexed_reviewed", 0) > 0
                             and any(ref.get("kind") == "public_reference" for ref in references)))}
