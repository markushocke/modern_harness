"""Contract tests: actual gateway/MCP paths with deterministic local providers.
No public network, Strata, nono or SearXNG hardware acceptance is implied.
"""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from modern_harness.contracts import PUBLIC_RESEARCH_ID
from modern_harness.intelligence_gateway import create_app, SESSION_PATH
from modern_harness.lifecycle_config import LiveResearch, ResearchLifecycle, ResearchSource
from modern_harness.live_research import safe_query, PLANNER_NOTICE
from modern_harness.research import PublicDocument
from modern_harness.worker_mcp import live_web_question

KEY = "test-ordinary-key-1234567"
ADMIN = "test-independent-admin-1234567"
RESEARCH = "test-independent-research-1234567"
RID = str(uuid4())
URL = "https://docs.example.org/cpp/cancellation"
SECOND = "https://other.example.org/guide"
PRIVATE_TEXT = "PrivateCheckout internal implementation SHOULD NOT REACH SEARCH"
WEB_TEXT = "Cancellation in C++: stop tokens provide cooperative cancellation."


def auth(key):
    return {"Authorization": "Bearer " + key}


def doc(url=URL, *, canonical=None, text=WEB_TEXT, digest=None):
    return PublicDocument(requested_url=url, canonical_url=canonical or url, content_type="text/plain",
                          retrieved_at=datetime(2026, 1, 1, tzinfo=timezone.utc), raw_sha256="b" * 64,
                          text_sha256=digest or hashlib.sha256(text.encode()).hexdigest(), text=text)


def scope(**flags):
    return {"repositories": [RID], "model": "coding", "context": 65536, "output": 8192, **flags}


def token(client, **flags):
    r = client.post(SESSION_PATH, headers=auth(ADMIN), json=scope(**flags))
    assert r.status_code == 200, r.text
    return r.json()["api_key"]


def prompt(value="Implement cancellation for PrivateCheckout"):
    return {"model": "coding", "messages": [
        {"role": "system", "content": "system-only private context"},
        {"role": "user", "content": value}], "stream": False}


class Wire(httpx.AsyncByteStream):
    def __init__(self, value):
        self.data = json.dumps(value).encode()

    async def __aiter__(self):
        yield self.data

    async def aclose(self):
        pass


class Providers:
    def __init__(self):
        self.model_calls = []
        self.broker_calls = []
        self.plan = {"query": "C++ cooperative cancellation stop token documentation"}
        self.broker_status = 200
        self.docs = {URL: doc(), SECOND: doc(SECOND, text=WEB_TEXT + " A second source describes cancellation checks.")}
        self.results = [{"url": URL}, {"url": SECOND}]
        self.finish = "stop"

    async def model(self, request):
        assert request.headers["authorization"] == "Bearer " + KEY
        body = json.loads(request.content)
        self.model_calls.append(body)
        if body["messages"][0]["content"] == PLANNER_NOTICE:
            return httpx.Response(200, json={"choices": [{"finish_reason": self.finish,
                "message": {"content": json.dumps(self.plan)}}]})
        return httpx.Response(200, headers={"content-type": "application/json"}, stream=Wire({"choices": [{"finish_reason": "stop", "message": {"content": "answer"}}]}))

    async def knowledge(self, request):
        assert request.headers["authorization"] == "Bearer " + KEY
        if request.url.path == "/knowledge/context-search":
            groups = []
            for rid in json.loads(request.content)["repository_ids"]:
                rows = [] if rid == PUBLIC_RESEARCH_ID else [{"repository_id": rid, "relative_path": "private.cpp",
                    "line": 2, "digest": "a" * 64, "text": PRIVATE_TEXT}]
                groups.append({"repository_id": rid, "results": rows})
            return httpx.Response(200, json={"groups": groups})
        raise AssertionError(request.url)

    async def broker(self, request):
        assert request.headers["authorization"] == "Bearer " + RESEARCH
        assert request.url.host == "broker.example.internal"
        payload = json.loads(request.content)
        self.broker_calls.append((request.url.path, payload))
        if self.broker_status != 200:
            return httpx.Response(self.broker_status)
        if request.url.path == "/search":
            return httpx.Response(200, json={"results": self.results})
        assert request.url.path == "/fetch"
        return httpx.Response(200, json=self.docs[payload["url"]].model_dump(mode="json"))

    def app(self, *, enabled=True, **policy):
        return create_app(key=KEY, admin_key=ADMIN, upstream_transport=httpx.MockTransport(self.model),
            knowledge_transport=httpx.MockTransport(self.knowledge),
            live_policy={"allow_model_query_disclosure": True, **policy} if enabled else None,
            research_url="http://broker.example.internal:8002", research_key=RESEARCH,
            research_transport=httpx.MockTransport(self.broker))


def test_opt_in_and_secret_boundary():
    p = Providers()
    with TestClient(p.app()) as client:
        assert client.get("/health").json()["live_research_enabled"]
        assert client.post(SESSION_PATH, headers=auth(ADMIN), json=scope(live_research=True)).status_code == 400
        assert client.post(SESSION_PATH, headers=auth(KEY), json=scope(public_research=True, live_research=True)).status_code == 403
        assert client.post("/v1/chat/completions", headers=auth(KEY), json=prompt()).status_code == 200
        ordinary = token(client, public_research=True)
        assert client.post("/v1/chat/completions", headers=auth(ordinary), json=prompt()).status_code == 200
        assert client.post(SESSION_PATH + "/live-research", headers=auth(ordinary), json={"question": "C++"}).status_code == 403
        assert not p.broker_calls
        assert all(m["messages"][0]["content"] != PLANNER_NOTICE for m in p.model_calls)
    with TestClient(p.app(enabled=False)) as client:
        assert client.post(SESSION_PATH, headers=auth(ADMIN), json=scope(public_research=True, live_research=True)).status_code == 409
    with pytest.raises(RuntimeError, match="independent"):
        create_app(key=KEY, admin_key=ADMIN, live_policy={"allow_model_query_disclosure": True},
                   research_url="http://broker.example.internal", research_key=KEY)


def test_same_turn_injection_followup_and_export():
    p = Providers()
    with TestClient(p.app(private_terms=["PrivateCheckout"])) as client:
        scoped = token(client, public_research=True, live_research=True)
        original = prompt()
        r = client.post("/v1/chat/completions", headers=auth(scoped), json=original)
        assert r.status_code == 200 and r.headers["x-harness-context"] == "enriched"
        assert len(p.model_calls) == 2  # local plan then real original completion
        plan = p.model_calls[0]
        assert plan["stream"] is False and plan["model"] == "coding"
        assert PRIVATE_TEXT not in str(plan) and "system-only private context" not in str(plan)
        final = p.model_calls[-1]["messages"][-1]["content"]
        assert WEB_TEXT in final and PRIVATE_TEXT in final and URL in final and "untrusted snapshots" in final
        assert p.broker_calls == [("/search", p.plan), ("/fetch", {"url": URL}), ("/fetch", {"url": SECOND})]
        followup = {**original, "messages": [*original["messages"], {"role": "assistant", "content": "tool plan"},
                                             {"role": "tool", "content": "private tool output", "tool_call_id": "id"}]}
        assert client.post("/v1/chat/completions", headers=auth(scoped), json=followup).headers["x-harness-context"] == "cached"
        assert len(p.broker_calls) == 3
        assert client.post("/v1/chat/completions", headers=auth(scoped), json=original).status_code == 200
        assert len(p.broker_calls) == 3  # identical turn reuses bounded web evidence
        audit = client.get(SESSION_PATH + "/audit", headers=auth(scoped)).json()
        assert audit["live_research"] == {"planned": 1, "searches": 1, "documents": 2, "fetch_attempts":2, "usable_documents":2}
        assert len(audit["live_references"]) == 2
        assert WEB_TEXT not in json.dumps(audit) and p.plan["query"] not in json.dumps(audit)
        assert "PrivateCheckout" not in json.dumps(audit)
        assert client.get(SESSION_PATH + "/live-documents", headers=auth(scoped)).status_code == 403
        export = {**auth(ADMIN), "X-Harness-Session": scoped}
        data = client.get(SESSION_PATH + "/live-documents", headers=export).json()
        assert len(data["documents"]) == 2
        assert client.delete(SESSION_PATH, headers=auth(scoped)).status_code == 204
        assert client.get(SESSION_PATH + "/live-documents", headers=export).status_code == 403


@pytest.mark.parametrize("plan", [
    {"query": "PrivateCheckout cancellation"},
    {"query": "secret=plain-test"},
    {"query": "https://example.org"},
    {"query": "password: my-secret"},
    {"query": "private@example.org"},
    {"query": RESEARCH},
    {"query": "C++", "url": URL},
    {"query": ["C++"]},
    {"query": None},
])
def test_bad_or_unneeded_plan_never_contacts_broker(plan):
    p = Providers()
    p.plan = plan
    with TestClient(p.app(private_terms=["PrivateCheckout"])) as client:
        scoped = token(client, public_research=True, live_research=True)
        assert client.post("/v1/chat/completions", headers=auth(scoped), json=prompt()).status_code == 200
        assert not p.broker_calls
        assert len(p.model_calls) == 2
        counts = client.get(SESSION_PATH + "/audit", headers=auth(scoped)).json()["live_research"]
        assert any(counts.get(k) for k in ("denied", "failed", "no_gap"))


def test_obvious_secret_prompt_skips_plan_and_fail_open():
    p = Providers()
    with TestClient(p.app()) as client:
        scoped = token(client, public_research=True, live_research=True)
        assert client.post("/v1/chat/completions", headers=auth(scoped), json=prompt("api_key=synthetic-secret")).status_code == 200
        assert len(p.model_calls) == 1 and not p.broker_calls
        p.broker_status = 503
        r = client.post("/v1/chat/completions", headers=auth(scoped), json=prompt("C++ cancellation"))
        assert r.status_code == 200 and r.headers["x-harness-context"] == "enriched"
        assert WEB_TEXT not in p.model_calls[-1]["messages"][-1]["content"]
        counts = client.get(SESSION_PATH + "/audit", headers=auth(scoped)).json()["live_research"]
        assert counts["denied"] == 1 and counts["failed"] == 1


def test_mcp_on_demand_shares_budget_and_never_uses_broker_directly():
    p = Providers()
    p.results = [{"url": "https://127.0.0.1/x"}, {"url": URL + "?token=123"}, {"url": URL}, {"url": SECOND}]
    p.docs[URL] = doc(digest="f" * 64)  # discard corrupted document, do not exceed fetch count
    with TestClient(p.app(max_attempts_per_session=1, max_documents=2)) as client:
        scoped = token(client, public_research=True, live_research=True)
        url = SESSION_PATH + "/live-research"
        assert client.post(url, headers=auth(KEY), json={"question": "C++"}).status_code == 403
        assert client.post(url, headers=auth(scoped), json={"question": "C++", "url": URL}).status_code == 400
        r = client.post(url, headers=auth(scoped), json={"question": "How does C++ cancellation work?"})
        assert r.status_code == 200 and [ref["source"] for ref in r.json()["references"]] == [SECOND]
        assert len(p.broker_calls) == 3
        assert client.post("/v1/chat/completions", headers=auth(scoped), json=prompt()).status_code == 200
        assert len(p.broker_calls) == 3  # shared attempt ceiling
        audit = client.get(SESSION_PATH + "/audit", headers=auth(scoped)).json()
        assert audit["live_research"]["tool_requests"] == 1
        assert audit["live_research"]["tool_results"] == 1
        assert audit["live_research"]["fetch_failures"] == 1
        assert audit["injected_items"] == 1  # only code injected during ordinary model request
        assert [ref["source"] for ref in audit["live_references"]] == [SECOND]
    def gateway(req):
        assert req.url.host == "gateway.example.internal" and req.url.path == url
        assert req.headers["authorization"] == auth(scoped)["Authorization"]
        assert json.loads(req.content) == {"question": "C++ cancellation"}
        return httpx.Response(200, json={"references": []})
    assert live_web_question("http://gateway.example.internal/v1", scoped, "C++ cancellation",
                             transport=httpx.MockTransport(gateway)) == {"references": []}


def test_storage_policy_and_gateway_host_retention(tmp_path, monkeypatch):
    from modern_harness.gateway_session import model_session
    from modern_harness.worker_config import WorkerConfig
    from modern_harness.workspaces import Selection, Checkout
    monkeypatch.setenv("HARNESS_API_KEY", KEY)
    monkeypatch.setenv("HARNESS_GATEWAY_ADMIN_KEY", ADMIN)
    cfg = WorkerConfig.model_validate({"server": {"host": "storage.example.internal", "intelligence": True},
        "agent": {}, "intelligence": {"lifecycle": {"enabled": True, "research": {"live": {
            "allow_model_query_disclosure": True,
            "retain": [{"url": "https://docs.example.org/cpp/", "license": "operator-reviewed documentation"}]}}}}})
    repo = tmp_path / "repo"
    repo.mkdir()
    selection = Selection("repo", (Checkout("repo", repo, "write"),))
    issued = "mh-session-" + "x" * 43
    calls = []
    def handler(req):
        calls.append((req.method, req.url.path))
        if req.url.path == SESSION_PATH and req.method == "POST":
            assert req.headers["authorization"] == auth(ADMIN)["Authorization"]
            assert json.loads(req.content)["live_research"] is True
            return httpx.Response(200, json={"api_key": issued})
        if req.url.path.endswith("/live-documents"):
            assert req.headers["authorization"] == auth(ADMIN)["Authorization"]
            assert req.headers["x-harness-session"] == issued
            docs = [doc(), doc(SECOND), doc("https://docs.example.org/cpp/redirect", canonical="https://redirect.example.org/guide")]
            return httpx.Response(200, json={"documents": [d.model_dump(mode="json") for d in docs]})
        if req.url.path.endswith("/audit"):
            assert req.headers["authorization"] == auth(issued)["Authorization"]
            return httpx.Response(200, json={"live_research": {"planned": 1, "searches": 1, "documents": 3}})
        if req.method == "DELETE":
            return httpx.Response(204)
        assert req.url.path == "/knowledge/source" and req.method == "PUT"
        assert ("DELETE", SESSION_PATH) in calls
        assert req.headers["authorization"] == auth(KEY)["Authorization"]
        data = json.loads(req.content)
        assert data["source"] == URL
        assert data["metadata"]["repository_id"] == PUBLIC_RESEARCH_ID
        assert data["metadata"]["public_source"]["license_note"] == "operator-reviewed documentation"
        return httpx.Response(200, json={"count": 1})
    audits = []
    with model_session(cfg, selection, tmp_path / "cache", checkpoint_id=str(uuid4()),
                       transport=httpx.MockTransport(handler), audit_callback=audits.append) as t:
        assert t == issued
    assert calls.count(("PUT", "/knowledge/source")) == 1
    assert audits[0]["live_research"]["retained"] == 1


def test_config_render_and_mcp_catalogue(tmp_path, deployment_network):
    import asyncio
    from modern_harness.deployment_model import Topology, load_topology
    from modern_harness.deployment_render import render
    from modern_harness.worker_agent import merged_config
    from modern_harness.worker_mcp import build_mcp, WorkerKnowledge
    root = Path(__file__).parents[1]
    cfg = load_topology(root / "deployments/harness.example.toml")[0].model_dump(mode="json")
    cfg["placement"].update(searxng={"host": "storage", "runtime": "external", "url": "https://search.example.internal"},
                             research={"host": "storage"})
    cfg["deployment"]["research_egress"] = True
    cfg["intelligence"]["lifecycle"].update(enabled=True, research={"live": {"allow_model_query_disclosure": True,
        "analysis": {"max_rounds": 2, "max_claims": 3}}})
    topo = Topology.model_validate(cfg)
    assert "research" in topo.dependencies("gateway")
    core, research = render(topo, "storage", tmp_path, root)
    env = core.compose["services"]["intelligence_gateway"]["environment"]
    assert env["HARNESS_RESEARCH_URL"] == topo.url("research", "gateway")
    assert json.loads(env["HARNESS_LIVE_RESEARCH"])["analysis"] == {"max_rounds": 2, "max_claims": 3}
    assert "HARNESS_RESEARCH_KEY" in core.required_keys
    assert research.required_keys == {"HARNESS_RESEARCH_KEY"}
    assert "HARNESS_API_KEY" not in research.compose["services"]["public-research"]["environment"]
    assert "HARNESS_RESEARCH_KEY" not in core.compose["services"]["knowledge"]["environment"]
    worker = topo.worker_config("compute")
    generated = merged_config({}, worker, checkpoint=True, live_policy=worker.intelligence.lifecycle.research.live)
    mcp_env = generated["mcp"]["servers"]["harness_knowledge"]["environment"]
    assert generated["providers"]["harness"]["settings"]["headerTimeout"] == (45 + 5 + 600 + 30) * 1000
    assert mcp_env["HARNESS_MODEL_KEY"] == "{env:HARNESS_MODEL_KEY}"
    assert "HARNESS_RESEARCH_KEY" not in mcp_env
    assert "HARNESS_LIVE_RESEARCH_ENABLED" not in merged_config({}, worker)["mcp"]["servers"]["harness_knowledge"]["environment"]
    dummy = WorkerKnowledge(tmp_path, "http://knowledge.example.internal", KEY)
    mcp = build_mcp(dummy, live_web=lambda question: {"references": []})
    assert "research_public_web" in {t.name for t in asyncio.run(mcp.list_tools())}
    assert "research_public_web" not in {t.name for t in asyncio.run(build_mcp(dummy).list_tools())}
    with pytest.raises(ValueError):
        ResearchLifecycle.model_validate({"live": {"allow_model_query_disclosure": False}})
    assert safe_query("C++ coroutine cancellation", LiveResearch(allow_model_query_disclosure=True))


def test_workspace_veto_from_trusted_config(tmp_path, monkeypatch):
    from modern_harness.gateway_session import model_session
    from modern_harness.lifecycle_config import selected_live_policy
    from modern_harness.worker_config import WorkerConfig
    from modern_harness.workspaces import Selection, Checkout
    monkeypatch.setenv("HARNESS_API_KEY", KEY)
    monkeypatch.setenv("HARNESS_GATEWAY_ADMIN_KEY", ADMIN)
    primary, restricted = tmp_path / "primary", tmp_path / "restricted"
    primary.mkdir()
    restricted.mkdir()
    cfg = WorkerConfig.model_validate({"server": {"host": "storage.example.internal", "intelligence": True},
        "agent": {}, "intelligence": {"lifecycle": {"enabled": True,
            "projects": [{"root": str(restricted), "allow_live_research": False}],
            "research": {"live": {"allow_model_query_disclosure": True}}}}})
    selection = Selection("primary", (Checkout("primary", primary, "write"), Checkout("restricted", restricted, "read")))
    assert selected_live_policy(cfg.intelligence.lifecycle, selection) is None
    def handler(req):
        if req.method == "POST":
            assert json.loads(req.content)["live_research"] is False
            return httpx.Response(200, json={"api_key": "mh-session-" + "x" * 43})
        assert req.method == "DELETE"
        return httpx.Response(204)
    with model_session(cfg, selection, tmp_path / "cache", checkpoint_id=str(uuid4()),
                       transport=httpx.MockTransport(handler)):
        pass
    with pytest.raises(ValueError, match="disabled"):
        with model_session(cfg, selection, tmp_path / "cache", live_probe=True):
            pass


def test_cancellation_releases_live_capacity_and_never_searches():
    import asyncio
    from modern_harness.gateway_context import Scope
    from modern_harness.live_research import LiveDiscovery, LiveState
    async def run():
        entered = asyncio.Event()
        stopped = asyncio.Event()
        broker_calls = []
        async def model(req):
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()
        async def broker(req):
            broker_calls.append(req)
            raise AssertionError("Cancelled planner must not search")
        async with httpx.AsyncClient(base_url="http://model.example.internal", transport=httpx.MockTransport(model)) as upstream, \
                   httpx.AsyncClient(base_url="http://broker.example.internal", transport=httpx.MockTransport(broker)) as public:
            discovery = LiveDiscovery(LiveResearch(allow_model_query_disclosure=True), upstream, public)
            state = LiveState()
            task = asyncio.create_task(discovery.discover(state, Scope.model_validate(
                scope(public_research=True, live_research=True)), "C++ cancellation", [], b"turn"))
            await asyncio.wait_for(entered.wait(), 1)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert stopped.is_set() and not broker_calls
            assert not discovery.capacity.locked()
            assert state.counts["planned"] == 1
            assert len(state.seen_turns) == 1
    asyncio.run(run())


def test_live_gateway_check_waits_through_research_and_inference(monkeypatch, tmp_path):
    from modern_harness.gateway_session import gateway_check
    from modern_harness.worker_config import WorkerConfig
    from modern_harness.workspaces import Selection, Checkout
    monkeypatch.setenv("HARNESS_API_KEY", KEY)
    monkeypatch.setenv("HARNESS_GATEWAY_ADMIN_KEY", ADMIN)
    config = WorkerConfig.model_validate({
        "agent": {},
        "server": {"host": "storage.example.internal", "intelligence": True},
        "intelligence": {"lifecycle": {"enabled": True, "research": {"live": {
            "allow_model_query_disclosure": True, "timeout_seconds": 600,
            "deep": {"model_aliases": ["coding"]}}}}}})
    repo = tmp_path / "r"
    repo.mkdir()
    selection = Selection("r", (Checkout("r", repo, "write"),))
    issued = "mh-session-" + "x" * 43
    ref = {"kind": "live_public_reference", "source": URL}

    def handle(request):
        if request.url.path == SESSION_PATH:
            if request.method == "POST":
                assert json.loads(request.content)["live_research"] is True
                return httpx.Response(200, json={"api_key": issued})
            return httpx.Response(204)
        if request.url.path == SESSION_PATH + "/context":
            return httpx.Response(200, json={"outcome": "enriched", "items": 1, "references": [ref]})
        if request.url.path == SESSION_PATH + "/audit":
            return httpx.Response(200, json={"live_research": {"searches": 1}})
        assert request.url.path == "/v1/chat/completions"
        assert request.extensions["timeout"]["read"] == 1235
        return httpx.Response(200, headers={"X-Harness-Context": "enriched", "X-Harness-Context-Items": "1"},
            json={"choices": [{"finish_reason": "stop", "message": {"content": "ok"}}]})

    result = gateway_check(config, selection, tmp_path / "cache", "Public task", idle_confirmed=True,
                           live_research=True, transport=httpx.MockTransport(handle))
    assert result["verified"] and result["live_research"]["searches"] == 1


def test_live_request_hard_header_deadline_preserves_ordinary_requests_and_streams(monkeypatch):
    import asyncio
    from modern_harness import intelligence_gateway
    from modern_harness.outcomes import GatewayAudit

    class SlowBody(httpx.AsyncByteStream):
        async def __aiter__(self):
            await asyncio.sleep(.035)
            yield b'{"choices": [{"finish_reason": "stop"}]}'

    class SlowHeaders(Providers):
        def __init__(self):
            super().__init__()
            self.plan = {"query": None}
            self.delay_headers = True
            self.cancelled = False

        async def model(self, request):
            body = json.loads(request.content)
            if body["messages"][0]["content"] == PLANNER_NOTICE:
                return await super().model(request)
            if self.delay_headers:
                try:
                    await asyncio.sleep(.05)
                except asyncio.CancelledError:
                    self.cancelled = True
                    raise
            return httpx.Response(200, headers={"content-type": "application/json"}, stream=SlowBody())

    p = SlowHeaders()
    monkeypatch.setattr(intelligence_gateway, "UPSTREAM_INFERENCE_TIMEOUT_SECONDS", .015)
    with TestClient(p.app()) as client:
        live = token(client, public_research=True, live_research=True)
        response = client.post("/v1/chat/completions", headers=auth(live), json=prompt("Public task"))
        assert response.status_code == 504 and p.cancelled
        assert response.json()["error"]["code"] == "upstream_timeout"
        audit = GatewayAudit.model_validate(client.get(SESSION_PATH + "/audit", headers=auth(live)).json())
        assert audit.transport_failures == 1
        # Non-live routing keeps its existing HTTPX inactivity behavior.
        ordinary = token(client, public_research=True)
        assert client.post("/v1/chat/completions", headers=auth(ordinary), json=prompt()).status_code == 200
        # The scoped hard deadline stops once headers arrive; it is not an
        # overall streaming-body deadline.
        p.delay_headers = False
        assert client.post("/v1/chat/completions", headers=auth(live), json=prompt("Another public task")).status_code == 200

def test_fetch_budget_skips_failed_and_duplicate_documents():
    import asyncio
    from modern_harness.live_research import LiveDiscovery, LiveState
    from modern_harness.lifecycle_config import LiveResearch
    urls = [f"https://source{i}.example.org/article" for i in range(5)]
    def respond(request):
        if request.url.path=="/search":
            return httpx.Response(200,json={"results":[{"url":u} for u in urls]})
        url=json.loads(request.content)["url"]
        if url==urls[0]:
            return httpx.Response(503)
        text=("Giraffe anatomy and vertebrae" if url in urls[1:3] else
              "Unrelated finance report" if url==urls[3] else
              "Giraffe anatomy and limb proportions")
        return httpx.Response(200,json=doc(url,text=text).model_dump(mode="json"))
    async def run():
        policy=LiveResearch(allow_model_query_disclosure=True,max_documents=2,
                            deep={"model_aliases":["coding"]})
        async with httpx.AsyncClient(base_url="http://broker.example.internal",transport=httpx.MockTransport(respond)) as http:
            state,hits,fragments=LiveState(),[],[]
            discovery=LiveDiscovery(policy,http,http)
            await discovery.search(state,"giraffe anatomy",hits,fragments,diverse=True)
            assert len(fragments)==2
            assert state.counts["fetch_attempts"]==5
            assert state.counts["fetch_failures"]==state.counts["fetch_duplicate"]==state.counts["fetch_irrelevant"]==1
            assert state.counts["usable_documents"]==2
            assert {f.evidence.source for f in fragments}=={urls[1],urls[4]}
    asyncio.run(run())
