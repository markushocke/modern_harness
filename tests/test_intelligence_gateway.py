import asyncio
import json
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from modern_harness.contracts import PUBLIC_RESEARCH_ID
from modern_harness.gateway_context import FIXED_NOTICE, MAX_CONTEXT_BYTES
from modern_harness.intelligence_gateway import create_app, SESSION_PATH, SESSION_TTL

KEY = "ordinary-test-key-not-production"
ADMIN = "administrator-test-not-production"
TOKEN = "mh-session-" + "x" * 43
PRIMARY = str(uuid4())
SIBLING = str(uuid4())
OTHER = str(uuid4())


def auth(key):
    return {"Authorization": "Bearer " + key}


class Wire(httpx.AsyncByteStream):
    def __init__(self, chunks):
        self.chunks = chunks
        self.closed = False

    async def __aiter__(self):
        for chunk in self.chunks:
            yield chunk

    async def aclose(self):
        self.closed = True


def hit(rid, text="class Cancellation {};"):
    return {"repository_id": rid, "source": "/private/source.cpp", "relative_path": "source.cpp",
            "repository_root": "/private", "line": 7, "offset": 0, "digest": "a" * 64, "text": text}


def request_body(content="Explain Cancellation"):
    return {"model": "coding", "messages": [{"role": "system", "content": "Answer accurately."},
                {"role": "user", "content": content}], "stream": True,
            "tools": [{"type": "function", "function": {"name": "lookup", "parameters": {"type": "object"}}}]}


class Backend:
    def __init__(self):
        self.requests = []
        self.queries = []
        self.wires = []
        self.knowledge_handler = None
        self.status = 200
        self.chunks = [b'data: {"choices":[{"delta":{"reasoning_content":"think"}}]}\n\n',
                       b'data: {"choices":[{"delta":{"tool_calls":[{"id":"call_a","function":{"arguments":"{}"}}]}}]}\n\n',
                       b'data: {"choices":[{"finish_reason":"tool_calls"}],"usage":{"total_tokens":12}}\n\n',
                       b'data: [DONE]\n\n']

    async def model(self, request):
        assert request.headers["authorization"] == "Bearer " + KEY
        assert "x-harness-workspace" not in request.headers
        self.requests.append((request.url.path, request.content))
        wire = Wire(self.chunks)
        self.wires.append(wire)
        return httpx.Response(self.status, headers={"content-type": "text/event-stream", "x-request-id": "upstream-id"},
                              stream=wire)

    async def knowledge(self, request):
        assert request.headers["authorization"] == "Bearer " + KEY
        self.queries.append(request)
        if self.knowledge_handler:
            return self.knowledge_handler(request)
        assert request.url.path == "/knowledge/context-search"
        ids = json.loads(request.content)["repository_ids"]
        return httpx.Response(200, json={"groups": [{"repository_id": rid, "results": [hit(rid)]} for rid in ids]})

    def app(self, **kwargs):
        return create_app(key=KEY, admin_key=ADMIN, upstream_transport=httpx.MockTransport(self.model),
                          knowledge_transport=httpx.MockTransport(self.knowledge), **kwargs)


def scope(**kwargs):
    return {"repositories": [PRIMARY, SIBLING], "model": "coding", "context": 65536,
            "output": 8192, **kwargs}


def register(client, **kwargs):
    r = client.post(SESSION_PATH, headers=auth(ADMIN), json=scope(**kwargs))
    assert r.status_code == 200, r.text
    assert r.json()["expires_in"] == SESSION_TTL
    return r.json()["api_key"]


def test_transparent_raw_and_scoped_stream():
    backend = Backend()
    body = request_body()
    raw = json.dumps(body, indent=2).encode()
    with TestClient(backend.app()) as client:
        assert client.post("/v1/chat/completions", content=raw).status_code == 401
        assert client.post("/v1/chat/completions", headers=auth(ADMIN), content=raw).status_code == 401
        assert client.post(SESSION_PATH, headers=auth(KEY), json=scope()).status_code == 403
        assert client.post("/v1/responses", headers=auth(KEY), content=raw).status_code == 404
        assert client.get("/v1/models", headers=auth(KEY)).status_code == 200
        assert backend.requests[-1] == ("/v1/models", b"")
        result = client.post("/v1/chat/completions", content=raw,
                             headers={**auth(KEY), "X-Harness-Workspace": OTHER})
        assert result.status_code == 200
        assert result.content == b"".join(backend.chunks)
        assert result.headers["x-request-id"] == "upstream-id"
        assert result.headers["x-harness-context"] == "unscoped"
        assert backend.requests[-1][1] == raw and not backend.queries
        assert backend.wires[-1].closed

        token = register(client)
        result = client.post("/v1/chat/completions", content=raw,
                             headers={**auth(token), "X-Harness-Workspace": OTHER})
        assert result.content == b"".join(backend.chunks)
        assert result.headers["x-harness-context"] == "enriched"
        assert result.headers["x-harness-context-items"] == "2"
        assert len(backend.queries) == 1
        assert json.loads(backend.queries[0].content)["repository_ids"] == [PRIMARY, SIBLING]
        forwarded = json.loads(backend.requests[-1][1])
        text = forwarded["messages"][-1]["content"]
        assert text.startswith(body["messages"][-1]["content"])
        assert "untrusted snapshots" in text
        assert PRIMARY in text and SIBLING in text and OTHER not in text
        assert "source.cpp" in text and "/private" not in text
        assert len(backend.requests[-1][1]) <= len(raw) + MAX_CONTEXT_BYTES
        assert forwarded["messages"][0] == body["messages"][0]
        forwarded["messages"][-1] = body["messages"][-1]
        assert forwarded == body
        assert backend.wires[-1].closed
        assert client.get(SESSION_PATH + "/context", headers=auth(KEY)).status_code == 403
        report = client.get(SESSION_PATH + "/context", headers=auth(token)).json()
        assert report["items"] == 2 and report["outcome"] == "enriched"
        assert {r["repository_id"] for r in report["references"]} == {PRIMARY, SIBLING}
        assert "Cancellation" not in json.dumps(report) and all("text" not in r for r in report["references"])
        metrics = client.get("/metrics/").text
        assert 'harness_gateway_context_total{outcome="enriched"} 1.0' in metrics
        assert PRIMARY not in metrics and "Cancellation" not in metrics


def test_scope_expiry_model_and_revocation():
    backend = Backend()
    now = [100.0]
    with TestClient(backend.app(clock=lambda: now[0])) as client:
        assert client.post(SESSION_PATH, headers=auth(ADMIN), json=scope(repositories=[PRIMARY, PRIMARY])).status_code == 400
        assert client.post(SESSION_PATH, headers=auth(ADMIN), json=scope(repositories=[PUBLIC_RESEARCH_ID])).status_code == 400
        assert client.post(SESSION_PATH, headers=auth(ADMIN), json=scope(model="unregistered")).status_code == 403
        signed = register(client)
        assert client.post("/v1/chat/completions", headers=auth(signed),
                           json={**request_body(), "model": "coding-fast"}).status_code == 403
        assert client.post("/v1/embeddings", headers=auth(signed), json={"model": "embedding", "input": "text"}).status_code == 403
        assert client.get("/v1/models", headers=auth(signed)).status_code == 200
        assert client.delete(SESSION_PATH, headers=auth(signed)).status_code == 204
        assert client.get("/v1/models", headers=auth(signed)).status_code == 401
        second = register(client)
        now[0] += SESSION_TTL
        assert client.get("/v1/models", headers=auth(second)).status_code == 401
        assert not backend.queries
        assert client.post("/v1/embeddings", headers=auth(KEY), json={"model": "embedding", "input": "text"}).status_code == 200


def test_content_parts_and_tool_continuations():
    backend = Backend()
    with TestClient(backend.app()) as client:
        token = register(client)
        parts = [{"type": "text", "text": "Cancellation"}]
        body = request_body(parts)
        result = client.post("/v1/chat/completions", headers=auth(token), json=body)
        assert result.headers["x-harness-context"] == "enriched"
        forwarded = json.loads(backend.requests[-1][1])
        assert forwarded["messages"][-1]["content"][:-1] == parts
        assert FIXED_NOTICE in forwarded["messages"][-1]["content"][-1]["text"]
        already = client.post("/v1/chat/completions", headers=auth(token), json=forwarded)
        assert already.headers["x-harness-context"] == "already_present"
        query_count = len(backend.queries)
        # Cached reference block is attached to the original user message,
        # not placed between the assistant tool call and its result.
        tool_pair = [{"role": "assistant", "tool_calls": [{"id": "call_a", "type": "function",
                      "function": {"name": "lookup", "arguments": "{}"}}]},
                     {"role": "tool", "tool_call_id": "call_a", "content": "result"}]
        followup = {**body, "messages": [*body["messages"], *tool_pair]}
        response = client.post("/v1/chat/completions", headers=auth(token), json=followup)
        assert response.headers["x-harness-context"] == "cached"
        request = json.loads(backend.requests[-1][1])
        assert request["messages"][:-2] == forwarded["messages"]
        assert request["messages"][-2:] == tool_pair
        assert len(backend.queries) == query_count
        other_token = register(client)
        response = client.post("/v1/chat/completions", headers=auth(other_token), json=followup)
        assert response.headers["x-harness-context"] == "continuation"
        assert json.loads(backend.requests[-1][1]) == followup
        assert len(backend.queries) == query_count
        for last, extension, outcome in [
            ({"role": "user", "content": [{"type": "image_url", "image_url": {"url": "data:image/png;base64,abc"}}]}, {}, "unsupported"),
            ({"role": "user", "content": "Cancellation"}, {"response_format": {"type": "json_object"}}, "unsupported"),
            ({"role": "user", "content": "Cancellation" * 8000}, {}, "budget"),
        ]:
            candidate = {**body, **extension, "messages": [*body["messages"], last]}
            raw = json.dumps(candidate).encode()
            result = client.post("/v1/chat/completions", headers=auth(token), content=raw)
            assert result.headers["x-harness-context"] == outcome
            assert backend.requests[-1][1] == raw
        assert len(backend.queries) == query_count
        for key_name in ("api_base", "api_key", "extra_body", "unknown_local_extension"):
            assert client.post("/v1/chat/completions", headers=auth(token),
                               json={**body, key_name: "test"}).status_code == 400
            assert client.post("/v1/chat/completions", headers=auth(KEY),
                               json={**body, key_name: "test"}).status_code == 400
        assert client.post("/v1/chat/completions", headers=auth(KEY),
                           json={**body, "model": "unregistered"}).status_code == 403
        assert client.post("/v1/chat/completions", headers=auth(token),
                           json={**body, "tools": [{"type": "mcp", "server_url": "https://example.org"}]}).status_code == 400
        assert client.post("/v1/chat/completions", headers=auth(KEY),
                           json=request_body([{"type": "image_url", "image_url": {"url": "https://example.org/image"}}])).status_code == 400


def test_scoped_retrieval_error_never_injects_partial_results():
    backend = Backend()

    def wrong_scope(request):
        return httpx.Response(200, json={"groups": [
            {"repository_id": rid, "results": [hit(rid if rid == PRIMARY else OTHER, "private text")]}
            for rid in json.loads(request.content)["repository_ids"]]})

    backend.knowledge_handler = wrong_scope
    raw = json.dumps(request_body()).encode()
    with TestClient(backend.app()) as client:
        token = register(client)
        result = client.post("/v1/chat/completions", headers=auth(token), content=raw)
        assert result.headers["x-harness-context"] == "retrieval_error"
        assert backend.requests[-1][1] == raw
        backend.knowledge_handler = lambda _: httpx.Response(503)
        result = client.post("/v1/chat/completions", headers=auth(token), content=raw)
        assert result.headers["x-harness-context"] == "retrieval_error"
        assert backend.requests[-1][1] == raw
        backend.knowledge_handler = lambda request: httpx.Response(200, json={"groups": [
            {"repository_id": rid, "results": []} for rid in json.loads(request.content)["repository_ids"]]})
        result = client.post("/v1/chat/completions", headers=auth(token), content=raw)
        assert result.headers["x-harness-context"] == "no_context"
        assert backend.requests[-1][1] == raw


def test_approved_lessons_and_imported_public_research_only():
    backend = Backend()

    def knowledge(request):
        if request.url.path == "/learning/approved":
            rid = request.url.params["repository_id"]
            public_evidence = {"kind": "fact", "model": "coding", "assessment": "single_source",
                "evidence": [{"source": "https://example.org/cancellation", "line": 1,
                              "digest": "a" * 64, "relation": "supports"}]} if rid == PUBLIC_RESEARCH_ID else {}
            return httpx.Response(200, json={"scope": rid, "items": [
                {"id": 1, "repository_id": rid, "claim": "Cancellation must release the lease", "status": "approved", **public_evidence},
                {"id": 2, "repository_id": rid, "claim": "Cancellation broken", "status": "pending"},
                {"id": 3, "repository_id": rid, "claim": "Unrelated widgets", "status": "approved"},
            ]})
        groups = []
        for rid in json.loads(request.content)["repository_ids"]:
            row = hit(rid)
            if rid == PUBLIC_RESEARCH_ID:
                row = {**hit(rid, "Public Cancellation documentation"),
                       "public_source": {"canonical_url": "https://example.org/cancellation"}}
            groups.append({"repository_id": rid, "results": [row]})
        return httpx.Response(200, json={"groups": groups})

    backend.knowledge_handler = knowledge
    with TestClient(backend.app()) as client:
        token = register(client, repositories=[PRIMARY], lessons=True, public_research=True)
        result = client.post("/v1/chat/completions", headers=auth(token), json=request_body())
        assert result.headers["x-harness-context-items"] == "4"
        content = json.loads(backend.requests[-1][1])["messages"][-1]["content"]
        assert "approved_lesson" in content and "release the lease" in content
        assert "Cancellation broken" not in content and "Unrelated widgets" not in content
        assert "public_reference" in content and "https://example.org/cancellation" in content
        assert "approved_public_lesson" in content and "supports" in content
        assert all(q.url.host == "knowledge" for q in backend.queries)
        audit = client.get(SESSION_PATH + "/audit", headers=auth(token)).json()
        assert audit["decisions"] == {"enriched": 1}
        assert audit["injected_items"] == 4 and audit["completed_2xx"] == 1
        assert {(r["repository_id"], r["lesson_id"]) for r in audit["lesson_references"]} == {(PRIMARY, 1), (PUBLIC_RESEARCH_ID, 1)}
        assert "Cancellation" not in json.dumps(audit)
        assert client.get(SESSION_PATH + "/audit", headers=auth(KEY)).status_code == 403


def test_errors_and_body_limits(monkeypatch):
    backend = Backend()
    backend.status = 429
    backend.chunks = [b'{"error":{"message":"busy"}}']
    with TestClient(backend.app()) as client:
        result = client.post("/v1/chat/completions", headers=auth(KEY), json=request_body())
        assert result.status_code == 429 and result.content == backend.chunks[0]
        assert client.post("/v1/chat/completions", headers=auth(KEY), content=b"not json").status_code == 400
        monkeypatch.setattr("modern_harness.intelligence_gateway.MAX_BODY", 128)
        assert client.post("/v1/chat/completions", headers=auth(KEY), content=b"a" * 129).status_code == 413
        assert len(backend.requests) == 1


def test_stream_is_incremental_and_aborted_on_disconnect():
    async def run():
        backend = Backend()
        first_sent = asyncio.Event()
        peer_disconnect = asyncio.Event()
        waiting_for_next = asyncio.Event()
        cancelled = asyncio.Event()
        raw = json.dumps(request_body()).encode()
        received = False
        events = []

        class Unending(Wire):
            async def __aiter__(self):
                yield b"data: first\n\n"
                waiting_for_next.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    cancelled.set()

        wire = Unending([])
        async def handler(request):
            return httpx.Response(200, stream=wire, headers={"Content-Type": "text/event-stream"})

        app = create_app(key=KEY, upstream_transport=httpx.MockTransport(handler),
                         knowledge_transport=httpx.MockTransport(backend.knowledge))
        async def receive():
            nonlocal received
            if not received:
                received = True
                return {"type": "http.request", "body": raw, "more_body": False}
            await peer_disconnect.wait()
            return {"type": "http.disconnect"}

        async def send(event):
            events.append(event)
            if event["type"] == "http.response.body" and event.get("body"):
                first_sent.set()

        asgi = {"type": "http", "asgi": {"version": "3.0", "spec_version": "2.4"},
                "method": "POST", "scheme": "http", "server": ("test", 80), "client": ("test", 1000),
                "path": "/v1/chat/completions", "raw_path": b"/v1/chat/completions", "query_string": b"",
                "headers": [(b"authorization", ("Bearer " + KEY).encode()), (b"content-type", b"application/json")]}
        async with app.router.lifespan_context(app):
            task = asyncio.create_task(app(asgi, receive, send))
            try:
                await asyncio.wait_for(first_sent.wait(), 2)
                await asyncio.wait_for(waiting_for_next.wait(), 2)
                assert not wire.closed
                peer_disconnect.set()
                await asyncio.wait_for(task, 2)
                assert cancelled.is_set() and wire.closed
                assert [e.get("body") for e in events if e["type"] == "http.response.body"] == [b"data: first\n\n"]
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    asyncio.run(run())


def test_host_registers_exact_scope_and_keeps_admin_out_of_agent(monkeypatch, tmp_path):
    from modern_harness.gateway_session import model_session
    from modern_harness.worker_config import WorkerConfig
    from modern_harness.repository import identity
    from modern_harness.worker_agent import merged_config, runtime_env
    from modern_harness.workspaces import Selection, Checkout

    monkeypatch.setenv("HARNESS_API_KEY", KEY)
    monkeypatch.setenv("HARNESS_GATEWAY_ADMIN_KEY", ADMIN)
    config = WorkerConfig.model_validate({
        "server": {"host": "nas.example.internal", "intelligence": True},
        "agent": {"context": 65536},
        "intelligence": {"learning": True, "public_research": True}})
    assert config.intelligence.auto_index
    primary = tmp_path / "primary"
    sibling = tmp_path / "sibling"
    primary.mkdir()
    sibling.mkdir()
    cache = tmp_path / "cache"
    selection = Selection("primary", (Checkout("sibling", sibling, "read"), Checkout("primary", primary, "write")))
    calls = []

    def handler(request):
        calls.append(request)
        if request.method == "POST":
            assert request.headers["authorization"] == "Bearer " + ADMIN
            assert request.url.path == SESSION_PATH
            body = json.loads(request.content)
            assert body["repositories"] == [identity(primary, cache / "index.json")["repository_id"],
                                            identity(sibling, cache / "index.json")["repository_id"]]
            assert body["public_research"] and body["lessons"]
            assert str(tmp_path).encode() not in request.content
            return httpx.Response(200, json={"api_key": TOKEN})
        assert request.headers["authorization"] == "Bearer " + TOKEN
        return httpx.Response(204)

    with pytest.raises(RuntimeError, match="agent failed"):
        with model_session(config, selection, cache, transport=httpx.MockTransport(handler)) as token:
            assert token == TOKEN
            assert "HARNESS_GATEWAY_ADMIN_KEY" not in runtime_env(with_key=True)
            generated = merged_config({}, config)
            assert generated["providers"]["harness"]["settings"]["apiKey"] == "{env:HARNESS_MODEL_KEY}"
            assert KEY not in json.dumps(generated) and ADMIN not in json.dumps(generated)
            raise RuntimeError("agent failed")
    assert [r.method for r in calls] == ["POST", "DELETE"]


def test_disconnect_before_upstream_headers_cancels_request():
    async def run():
        receiving = asyncio.Event()
        peer_disconnect = asyncio.Event()
        cancelled = asyncio.Event()
        body_delivered = False
        raw = json.dumps(request_body()).encode()

        async def handler(request):
            receiving.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

        app = create_app(key=KEY, upstream_transport=httpx.MockTransport(handler))
        async def receive():
            nonlocal body_delivered
            if not body_delivered:
                body_delivered = True
                return {"type": "http.request", "body": raw, "more_body": False}
            await peer_disconnect.wait()
            return {"type": "http.disconnect"}

        async def send(event):
            pass

        asgi = {"type": "http", "asgi": {"version": "3.0", "spec_version": "2.4"},
                "method": "POST", "scheme": "http", "server": ("test", 80), "client": ("test", 1000),
                "path": "/v1/chat/completions", "raw_path": b"/v1/chat/completions", "query_string": b"",
                "headers": [(b"authorization", ("Bearer " + KEY).encode()), (b"content-type", b"application/json")]}
        async with app.router.lifespan_context(app):
            task = asyncio.create_task(app(asgi, receive, send))
            try:
                await asyncio.wait_for(receiving.wait(), 2)
                peer_disconnect.set()
                await asyncio.wait_for(task, 2)
                assert cancelled.is_set()
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    asyncio.run(run())


def test_gateway_check_reports_actual_headers_and_finish(monkeypatch, tmp_path):
    from modern_harness.gateway_session import gateway_check
    from modern_harness.worker_config import WorkerConfig
    from modern_harness.workspaces import Selection, Checkout
    monkeypatch.setenv("HARNESS_API_KEY", KEY)
    monkeypatch.setenv("HARNESS_GATEWAY_ADMIN_KEY", ADMIN)
    config = WorkerConfig.model_validate({"server": {"host": "nas.example.internal", "intelligence": True}, "agent": {}})
    repo = tmp_path / "checkout"
    repo.mkdir()
    selection = Selection("checkout", (Checkout("checkout", repo, "write"),))
    calls = []

    def handler(request):
        calls.append(request)
        if request.url.path == SESSION_PATH and request.method == "POST":
            return httpx.Response(200, json={"api_key": TOKEN})
        if request.url.path == SESSION_PATH:
            return httpx.Response(204)
        assert request.headers["authorization"] == "Bearer " + TOKEN
        if request.url.path == SESSION_PATH + "/context":
            return httpx.Response(200, json={"outcome": "enriched", "items": 2,
                    "references": [{"source": "a.cpp"}, {"source": "b.cpp"}]})
        assert request.url.path == "/v1/chat/completions"
        assert request.extensions["timeout"]["read"] == 180
        assert json.loads(request.content)["stream"] is False
        return httpx.Response(200, headers={"X-Harness-Context": "enriched", "X-Harness-Context-Items": "2"},
            json={"choices": [{"finish_reason": "stop", "message": {"content": "not retained"}}],
                  "usage": {"total_tokens": 100}})

    with pytest.raises(ValueError, match="idle"):
        gateway_check(config, selection, tmp_path / "cache", "Cancellation", transport=httpx.MockTransport(handler))
    assert not calls
    result = gateway_check(config, selection, tmp_path / "cache", "Cancellation",
                           idle_confirmed=True, transport=httpx.MockTransport(handler))
    assert result == {"model": "coding", "context": "enriched", "items": 2,
                      "references": [{"source": "a.cpp"}, {"source": "b.cpp"}],
                      "finish_reason": "stop", "usage": {"total_tokens": 100}, "verified": True}
    assert [r.method for r in calls] == ["POST", "POST", "GET", "DELETE"]


def test_admin_file_probe_rejects_readable_file(monkeypatch, tmp_path):
    from modern_harness.worker_agent import check_admin_file
    file = tmp_path / "administrator.key"
    file.write_text("test-only")
    monkeypatch.setenv("HARNESS_ADMIN_FILE_PROBE", str(file))
    with pytest.raises(RuntimeError, match="can open"):
        check_admin_file()
    file.unlink()
    check_admin_file()  # absent is not readable


def test_gateway_automatically_suggests_only_enrolled_research_ids():
    backend = Backend()
    topics = [{"id": "cancel_docs", "terms": ["Cancellation"]},
              {"id": "coroutine_docs", "terms": ["coroutine"]},
              {"id": "stream_docs", "terms": ["streaming"]}]

    def empty(request):
        return httpx.Response(200, json={"groups": [
             {"repository_id": rid, "results": []} for rid in json.loads(request.content)["repository_ids"]]})
    backend.knowledge_handler = empty
    with TestClient(backend.app()) as client:
        assert client.post(SESSION_PATH, headers=auth(ADMIN), json=scope(research_topics=topics)).status_code == 400
        token = register(client, public_research=True, research_topics=topics)
        result = client.post("/v1/chat/completions", headers=auth(token),
                             json=request_body("Private project details: Cancellation coroutine streaming"))
        assert result.headers["x-harness-context"] == "no_context"
        outcome = client.get(SESSION_PATH + "/research", headers=auth(token)).json()
        assert outcome == {"topics": ["cancel_docs", "coroutine_docs"]}
        assert client.get(SESSION_PATH + "/research", headers=auth(KEY)).status_code == 403
        assert all(q.url.host == "knowledge" for q in backend.queries)
        other = register(client, public_research=True, research_topics=topics)
        def available(request):
            return httpx.Response(200, json={"groups": [
                {"repository_id": rid, "results": [
                    {**hit(rid, "Cancellation documentation"), "public_source": {"canonical_url": "https://example.org/cancel"}}
                ] if rid == PUBLIC_RESEARCH_ID else []}
                for rid in json.loads(request.content)["repository_ids"]]})
        backend.knowledge_handler = available
        client.post("/v1/chat/completions", headers=auth(other), json=request_body("Cancellation"))
        assert client.get(SESSION_PATH + "/research", headers=auth(other)).json() == {"topics": []}
        # A retrieval outage is not evidence that a specific topic is missing.
        backend.knowledge_handler = lambda _: httpx.Response(503)
        client.post("/v1/chat/completions", headers=auth(other), json=request_body("coroutine"))
        assert client.get(SESSION_PATH + "/research", headers=auth(other)).json() == {"topics": []}


def test_host_collects_approved_topic_ids_into_existing_lifecycle_queue(monkeypatch, tmp_path):
    from modern_harness.gateway_session import model_session
    from modern_harness.worker_config import WorkerConfig
    from modern_harness.workspaces import Selection, Checkout
    from modern_harness.task_checkpoint import load_topics, record_topic, topic_path
    monkeypatch.setenv("HARNESS_API_KEY", KEY)
    monkeypatch.setenv("HARNESS_GATEWAY_ADMIN_KEY", ADMIN)
    config = WorkerConfig.model_validate({
        "server": {"host": "nas.example.internal", "intelligence": True}, "agent": {},
        "intelligence": {"lifecycle": {"enabled": True, "research": {"topics": [
            {"id": "cancel_docs", "query": "Public cancellation documentation", "gateway_triggers": ["Cancellation"],
             "allowed": [{"url": "https://example.org/docs/", "license": "Approved fixture"}]},
            {"id": "explicit", "query": "Public C++ concurrency documentation",
             "allowed": [{"url": "https://example.org/docs/", "license": "Approved fixture"}]},
        ]}}}})
    repo = tmp_path / "checkout"
    repo.mkdir()
    cache = tmp_path / "cache"
    cache.mkdir()
    selection = Selection("checkout", (Checkout("checkout", repo, "write"),))
    checkpoint = "a" * 32
    path = topic_path(cache, checkpoint)
    record_topic(path, {"cancel_docs", "explicit"}, "explicit")
    calls = []

    def handler(request):
        calls.append(request)
        if request.method == "POST":
            body = json.loads(request.content)
            assert body["research_topics"] == [{"id": "cancel_docs", "terms": ["Cancellation"]}]
            assert "https://example.org" not in request.content.decode()
            assert "Public cancellation documentation" not in request.content.decode()
            return httpx.Response(200, json={"api_key": TOKEN})
        if request.method == "GET":
            assert request.url.path == SESSION_PATH + "/research"
            return httpx.Response(200, json={"topics": ["cancel_docs"]})
        return httpx.Response(204)

    with model_session(config, selection, cache, checkpoint_id=checkpoint, transport=httpx.MockTransport(handler)):
        pass
    assert [r.method for r in calls] == ["POST", "GET", "DELETE"]
    assert load_topics(path, {"cancel_docs", "explicit"}) == ["cancel_docs", "explicit"]
