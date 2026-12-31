import importlib
import json
from uuid import uuid4
import zipfile

import httpx
import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from modern_harness.project_registry import Registry
from modern_harness.project_namespace import ProjectGrant, ProjectGeneration
from modern_harness.project_events import EventStore, host_event
from modern_harness.project_access import issue, reset_generation, ACTIVE


def auth(token):
    return {"Authorization": "Bearer " + token}


def grant(rid=None, **changes):
    return ProjectGrant(project_id=uuid4(), generation=1, session_id=uuid4(),
                        repositories=(rid or uuid4(),), **changes)


def test_registry_plain_directories_identity_overlap_and_lease(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    registry = Registry(tmp_path / "registry")
    first = registry.create("a", a, port=4097)
    assert first.selection().plain and first.selection().cwd == a
    assert not (a / ".git").exists()
    assert registry.get(cwd=a).project_id == first.project_id
    with pytest.raises(ValueError, match="overlap"):
        registry.create("overlap", a)
    with pytest.raises(ValueError, match="port"):
        registry.create("b", b, port=4097)
    second = registry.create("b", b, port=4098)
    with registry.lease(first), registry.lease(second):
        assert registry.busy(first) and registry.busy(second)
        with pytest.raises(ValueError, match="active"):
            with registry.lease(first):
                pytest.fail("overlapping operation")
    reset = registry.update(first, generation=2)
    assert reset.project_id == first.project_id
    registry.remove(reset)
    assert registry.create("a", a).project_id != first.project_id


def test_namespace_authorization_and_reset(monkeypatch, tmp_path):
    from modern_harness.knowledge import Knowledge
    from modern_harness import knowledge as knowledge_module
    from modern_harness import project_access
    legacy, administrator = "legacy-key-not-production", "project-admin-not-production"
    monkeypatch.setenv("HARNESS_API_KEY", legacy)
    monkeypatch.setenv("HARNESS_PROJECT_ADMIN_KEY", administrator)
    monkeypatch.setenv("MEMORY_DB", str(tmp_path / "memory.db"))
    monkeypatch.setenv("EMBED_DIM", "3")
    db = QdrantClient(":memory:")
    def embed(texts, query=False):
        return [{"index": i, "embedding": [1., 0., 0.],
                 "sparse": {"indices": [1], "values": [1.]}} for i in range(len(texts))]
    def knowledge():
        return Knowledge(db=db, embedder=embed)
    monkeypatch.setattr(knowledge_module, "Knowledge", knowledge)
    monkeypatch.setattr(db, "close", lambda: None)
    service = importlib.reload(importlib.import_module("modern_harness.service"))
    # Even identical repo/source IDs in different projects must not alias.
    a = grant(public_research=True,goal_workflow=True,goal_checks=(
        {"id":"fixture","kind":"command","methods":["functional"],"digest":"d"*64},))
    b = grant(a.repositories[0])
    def register(client, g):
        r = client.post("/internal/projects/session", headers=auth(administrator), json=g.model_dump(mode="json"))
        assert r.status_code == 200, r.text
        return r.json()["api_key"]
    def put(client, token, g, text):
        return client.put("/knowledge/source", headers=auth(token), json={
            "source": "fixture.cpp", "metadata": {"repository_id": str(g.repositories[0]),
                "repository_name": "fixture", "repository_root": "/fixture", "relative_path": "fixture.cpp",
                "digest": "a"*64},
            "fragments": [{"source": "fixture.cpp", "text": text}]})
    with TestClient(service.app) as client:
        assert client.post("/internal/projects/session", headers=auth(legacy), json=a.model_dump(mode="json")).status_code == 403
        goal_path="/internal/projects/goal"
        goal_owner="/internal/projects/goal-owner"
        generation=a.model_dump(mode="json",include={"project_id","generation"})
        start={"scope":generation,"change":{"revision":0,"action":"owner_set","objective":"Build and verify a local artifact."}}
        assert client.post(goal_owner,headers=auth(administrator),json=start).status_code==200
        ta, tb = register(client, a), register(client, b)
        assert client.get(goal_path,headers=auth(ta)).json()["goal"]["origin"]=="owner"
        assert client.get(goal_path,headers=auth(tb)).status_code==403
        assert client.get(goal_path,headers=auth(legacy)).status_code==403
        assert client.post(goal_owner,headers=auth(ta),json=start).status_code==403
        assert client.post(goal_owner,headers=auth(administrator),json=start).status_code==409
        forbidden={"revision":1,"action":"evidence","evidence":{"kind":"functional",
                   "receipt":"a"*64,"outcome":"passed","observation":"not an owner receipt"}}
        assert client.post(goal_path,headers=auth(ta),json=forbidden).status_code==403
        assert client.post(goal_path,headers=auth(ta),json={"revision":1,"action":"reserve_model"}).status_code==200
        assert client.post(goal_path,headers=auth(ta),json={"revision":1,"action":"reserve_model"}).status_code==409
        assert client.post(goal_path,headers=auth(ta),content=b"x"*65537).status_code==413
        assert client.post(goal_owner,headers=auth(administrator),json={"scope":generation,"history":True}).json()["history"][0]["revision"]==2
        def goal_change(revision,action,**payload):
            return client.post(goal_path,headers=auth(ta),json={"revision":revision,"action":action,**payload})
        proposal={"applicable":True,"vision":"Verified local artifact",
                  "criteria":[{"id":"C1","requirement":"Tested","acceptance":"Check completed","method":"functional"}],
                  "milestones":[{"id":"M1","deliverable":"Artifact","criteria":["C1"],"check":"Test"}]}
        assert goal_change(2,"proposal",proposal=proposal).status_code==200
        assert goal_change(3,"reserve_model").status_code==200
        assert goal_change(4,"critique",critique={"accepted":True}).status_code==200
        attempt={"milestone":"M1","outcome":"reported","observation":"done","next_action":"review"}
        assert goal_change(5,"progress",attempt=attempt).status_code==409
        reservation=goal_change(5,"check_start",check_milestone="M1").json()["goal"]
        run=reservation["check_runs"][-1]
        assert run["checks"][0]["id"]=="fixture"
        result={"id":"fixture","kind":"command","digest":"d"*64,"outcome":"failed","reason":"exit_nonzero","duration_ms":1}
        completed=goal_change(6,"check_finish",check_finish={"run_id":run["id"],"results":[result]})
        assert completed.status_code==200
        assert goal_change(7,"progress",attempt={**attempt,"check_run":run["id"]}).status_code==409
        assert goal_change(7,"progress",attempt={**attempt,"check_run":run["id"],"outcome":"needs_revision"}).status_code==200
        restricted = grant().model_copy(update={"notes":False,"learning":False,"live_research":False})
        tr=register(client,restricted)
        assert client.get("/memory/search",headers=auth(tr)).status_code==403
        assert client.get("/learning/approved",headers=auth(tr)).status_code==403
        assert client.get("/internal/projects/scope", headers=auth(ta)).json()["project_id"] == str(a.project_id)
        assert put(client, ta, a, "alpha").status_code == 200
        assert put(client, tb, b, "beta").status_code == 200
        gen = {"project_id":str(a.project_id),"generation":a.generation}
        assert client.post("/internal/projects/viewer",headers=auth(ta),json=gen).status_code==403
        view = client.post("/internal/projects/viewer",headers=auth(administrator),json=gen)
        assert view.status_code==200 and view.json()["expires_in"]==900
        viewer = view.json()["api_key"]
        assert client.get("/internal/projects/scope",headers=auth(viewer)).json()["read_only"]
        assert client.get(goal_path,headers=auth(viewer)).status_code==403
        assert client.post("/knowledge/search",headers=auth(viewer),json={"query":"fixture"}).json()[0]["text"]=="alpha"
        assert put(client, viewer, a, "bad").status_code==403
        assert client.get("/internal/projects/events",headers=auth(viewer)).status_code==403
        assert client.post("/memory",headers=auth(viewer),json={"scope":str(a.repositories[0]),"note":"bad"}).status_code==403
        trace_id = str(uuid4())
        parent_span=str(uuid4())
        assert client.get("/knowledge/info",headers={**auth(ta),"X-Harness-Trace":trace_id,"X-Harness-Parent-Span":parent_span}).status_code==200
        spans = client.get("/internal/projects/events",headers=auth(ta)).json()["events"]
        linked = [e for e in spans if e["trace_id"]==trace_id]
        assert [e["outcome"] for e in linked]==["started","completed"]
        assert linked[0]["span_id"]==linked[1]["span_id"]
        assert all(e["parent_span_id"]==parent_span for e in linked)
        assert all(e["session_id"]==str(a.session_id) for e in spans)
        assert all(e["trace_id"]!=trace_id for e in client.get("/internal/projects/events",headers=auth(tb)).json()["events"])
        assert client.get("/internal/projects/events",headers=auth(ta),params={"after":spans[-1]["id"]}).json()["events"]==[]
        for token, expected in ((ta, "alpha"), (tb, "beta")):
            result = client.post("/knowledge/search", headers=auth(token), json={"query":"fixture"}).json()
            assert [r["text"] for r in result] == [expected]
            assert client.post("/knowledge/search", headers=auth(token), json={"query":"x", "repository_id":str(uuid4())}).status_code == 403
            assert client.post("/mcp", headers=auth(token), json={}).status_code == 403
        assert client.post("/knowledge/search", headers=auth(legacy), json={"query":"fixture"}).json() == []
        rid = str(a.repositories[0])
        assert client.post("/memory", headers=auth(ta), json={"scope":rid,"note":"alpha-note"}).status_code == 200
        assert client.get("/memory/search", headers=auth(tb)).json()["total"] == 0
        assert client.get("/memory/search", headers=auth(legacy)).json()["total"] == 0
        # Simulate an in-flight writer: reset fences immediately, refuses deletion.
        ACTIVE[a.namespace] = 1
        try:
            assert client.post("/internal/projects/reset", headers=auth(administrator), json={"project_id":str(a.project_id),"generation":a.generation}).status_code == 409
            assert client.get("/knowledge/info", headers=auth(ta)).status_code == 401
        finally:
            del ACTIVE[a.namespace]
        payload = {"project_id":str(a.project_id),"generation":1}
        assert client.post("/internal/projects/reset", headers=auth(administrator), json=payload).json()["generation"] == 2
        assert client.post("/internal/projects/reset", headers=auth(administrator), json=payload).json()["generation"] == 2
        a2 = a.model_copy(update={"generation":2,"session_id":uuid4()})
        ta2 = register(client,a2)
        assert client.get(goal_path,headers=auth(ta2)).json()=={"goal":None}
        assert client.post(goal_owner,headers=auth(administrator),json={"scope":generation}).status_code==409
        assert client.get("/memory/search",headers=auth(ta2)).json()["total"] == 0
        assert client.post("/knowledge/search",headers=auth(ta2),json={"query":"fixture"}).json() == []
        assert client.post("/knowledge/search",headers=auth(tb),json={"query":"fixture"}).json()[0]["text"] == "beta"
        assert not (tmp_path/"projects-v1"/a.namespace).exists()
        assert client.get("/knowledge/info",headers=auth(viewer)).status_code==401
        assert client.post("/internal/projects/session",headers=auth(administrator),json=a.model_dump(mode="json")).status_code == 409


def test_gateway_uses_only_project_token_and_revocation(monkeypatch):
    from modern_harness.intelligence_gateway import create_app, SESSION_PATH
    legacy, admin = "legacy-key-not-production", "gateway-admin-not-production"
    g = grant()
    token = "mh-project-" + "A"*43
    valid = True
    seen = []
    async def knowledge(req):
        assert req.headers["authorization"] == "Bearer " + token
        if req.url.path == "/internal/projects/scope":
            return httpx.Response(200,json=g.model_dump(mode="json")) if valid else httpx.Response(401)
        body = json.loads(req.content)
        seen.append(body)
        seen.append(req.headers["x-harness-trace"])
        return httpx.Response(200,json={"groups":[{"repository_id":str(g.repositories[0]),"results":[]}]})
    async def model(req):
        assert req.headers["authorization"] == "Bearer " + legacy
        class Wire(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield b'{"choices":[{"message":{"content":"ok"},"finish_reason":"stop"}],"usage":{"prompt_tokens":42,"completion_tokens":2}}'
        return httpx.Response(200,headers={"content-type":"application/json"},stream=Wire())
    with TestClient(create_app(key=legacy,admin_key=admin,models="coding",
                              knowledge_transport=httpx.MockTransport(knowledge),
                              upstream_transport=httpx.MockTransport(model))) as client:
        scope={"repositories":[str(g.repositories[0])],"model":"coding","context":65536,"output":8192}
        r=client.post(SESSION_PATH,headers={**auth(admin),"X-Harness-Project-Session":token},json=scope)
        assert r.status_code==200 and r.json()["project_generation"]==g.namespace
        model_key = r.json()["api_key"]
        body={"model":"coding","messages":[{"role":"user","content":"giraffe anatomy"}]}
        client_trace,client_parent,conversation,message=map(str,(uuid4(),uuid4(),uuid4(),uuid4()))
        assert client.post("/v1/chat/completions",headers={**auth(model_key),"X-Harness-Trace":client_trace,
                "X-Harness-Parent-Span":client_parent,"X-Harness-Agent-Conversation":conversation,
                "X-Harness-Agent-Message":message},json=body).status_code==200
        assert seen[0]["repository_ids"]==scope["repositories"]
        trace=client.get(SESSION_PATH+"/events",headers=auth(model_key)).json()
        assert {e["stage"] for e in trace["events"]} >= {"request","context","headers","response"}
        assert all(e["session_id"]==str(g.session_id) for e in trace["events"])
        prompt_event = next(e for e in trace["events"] if e["stage"]=="backend_prompt_tokens")
        assert prompt_event["count"]==42 and prompt_event["outcome"]=="reported"
        assert prompt_event["trace_id"]==next(e["trace_id"] for e in trace["events"] if e["stage"]=="request")
        assert seen[1]==prompt_event["trace_id"]==client_trace
        assert prompt_event["parent_span_id"]==client_parent
        assert prompt_event["agent_conversation_id"]==conversation and prompt_event["agent_message_id"]==message
        incremental=client.get(SESSION_PATH+"/events",headers=auth(model_key),
                               params={"stream_id":trace["stream_id"],"after":trace["events"][-1]["sequence"]}).json()
        assert incremental["events"]==[] and incremental["start"]==trace["events"][-1]["sequence"]
        g = g.model_copy(update={"read_only":True})
        assert client.post(SESSION_PATH,headers={**auth(admin),"X-Harness-Project-Session":token},json=scope).status_code==403
        valid=False
        assert client.post("/v1/chat/completions",headers=auth(model_key),json=body).status_code==401
        assert client.get(SESSION_PATH+"/events",headers=auth(model_key)).status_code==403


def test_export_scoped_and_no_overwrite(tmp_path):
    g=grant()
    store=EventStore(tmp_path/"events.db",g)
    store.add(host_event(g.session_id,"launch","started"))
    store.add(host_event(uuid4(),"launch","failed"))
    output=tmp_path/"trace.zip"
    meta=store.bundle(output, session=str(g.session_id))
    assert meta["events"]==1
    with zipfile.ZipFile(output) as archive:
        rows=[json.loads(line) for line in archive.read("events.jsonl").splitlines()]
        assert rows[0]["project_id"]==str(g.project_id)
        assert rows[0]["session_id"]==str(g.session_id)
    with pytest.raises(FileExistsError):
        store.bundle(output)


def test_relevance_and_estimated_context_budget():
    from modern_harness.context_policy import relevant_fragment, estimated_tokens
    from modern_harness.gateway_context import Scope, query_and_budget, encode
    assert not relevant_fragment("giraffe anatomy", "}\n", "giraffe.cpp")
    assert not relevant_fragment("giraffe anatomy", "class CancellationToken {};")
    assert relevant_fragment("giraffe anatomy", "Giraffe skeletal anatomy.")
    assert relevant_fragment("Find `A::b`", "void A::b() {}")
    assert estimated_tokens(b'{"text":"ordinary words"}') < len(b'{"text":"ordinary words"}')
    body={"model":"coding","messages":[{"role":"user","content":"giraffe anatomy " * 1200}]}
    raw=encode(body)
    base=Scope(repositories=[uuid4()],model="coding",context=16384,output=1024)
    assert query_and_budget(body,raw,base)[2]=="budget"
    assert query_and_budget(body,raw,base.model_copy(update={"estimated_context":True}))[2]=="eligible"


def test_project_launch_scoped_environment(monkeypatch, tmp_path):
    import os
    from contextlib import contextmanager
    from modern_harness import project_cli, worker_agent, project_runtime
    from modern_harness.worker_config import WorkerConfig
    cfg=WorkerConfig.model_validate({"server":{"gateway":"http://example.test:4000/v1",
        "knowledge":"http://example.test:8001","intelligence":True},"agent":{}})
    monkeypatch.setattr(project_cli,"load_config",lambda *a,**k:(cfg,tmp_path/"config"))
    monkeypatch.setattr(worker_agent,"validate_launch",lambda *a,**k:None)
    monkeypatch.setenv("HARNESS_API_KEY","legacy-test-not-production")
    monkeypatch.setenv("HARNESS_GATEWAY_ADMIN_KEY","admin-test-not-production")
    captured=[]
    @contextmanager
    def scoped(config,grant):
        captured.append(grant)
        yield "mh-project-"+"x"*43
    monkeypatch.setattr(project_cli,"knowledge_session",scoped)
    def launch(config,path,selection,**kw):
        assert selection.plain
        assert os.environ["HARNESS_API_KEY"].startswith("mh-project-")
        assert project_runtime.root() == registry.generation_dir(p)
        assert registry.busy(p)
        return 0
    monkeypatch.setattr(worker_agent,"launch",launch)
    root=tmp_path/"source"
    root.mkdir()
    registry=Registry(tmp_path/"registry")
    p=registry.create("fixture",root)
    assert project_cli.start(registry,p)==0
    assert registry.get("fixture").state=="stopped"
    assert os.environ["HARNESS_API_KEY"]=="legacy-test-not-production"
    assert captured[0].project_id==p.project_id
    rows,_=project_cli.events(registry,p).snapshot()
    assert [r["stage"] for r in rows if r["component"]=="project"] == ["launch","launch"]
    assert {r["stage"] for r in rows if r["outcome"]=="unavailable"} >= {"opencode_hook_coverage","nono_audit_coverage"}


def test_parallel_http_diagnostic_submits_concurrently():
    import asyncio
    from modern_harness.inference_diagnostics import check_queue
    active=peak=0
    async def handler(request):
        nonlocal active,peak
        assert request.headers["authorization"]=="Bearer test"
        active+=1
        peak=max(peak,active)
        await asyncio.sleep(.01)
        active-=1
        return httpx.Response(200,headers={"content-type":"text/event-stream"},
                              content=b'data: {"choices":[{"delta":{"content":"ok"},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n')
    result=asyncio.run(check_queue("http://example.test","coding","test",transport=httpx.MockTransport(handler)))
    assert peak==4 and result["complete"] and len(result["parallel"])==4
    assert not result["queue_wait_verified"] and not result["batching_verified"]


def test_context_diagnostic_requires_ordered_nonce_recall():
    import asyncio,re
    from modern_harness.inference_diagnostics import check_context
    async def handler(request):
        body=json.loads(request.content)
        markers=re.findall(r"(?:START|MIDDLE|END)=([a-f0-9]{16})",body["messages"][0]["content"])
        return httpx.Response(200,json={"usage":{"prompt_tokens":1400},"choices":[
            {"message":{"content":" ".join(markers)}}]})
    result=asyncio.run(check_context("http://example.test","coding","test",input_bytes=4096,
                                     transport=httpx.MockTransport(handler)))
    assert result["recall_verified"] and result["prompt_tokens_reported"]==1400
    assert not result["kv_isolation_verified"]


def test_remote_event_windows_exact_gap_and_separate_streams(tmp_path, monkeypatch):
    from modern_harness import project_events as events
    from modern_harness.project_events import RemoteEvents
    monkeypatch.setattr(events, "MAX_REMOTE_EVENTS", 3)
    g = grant()
    store = EventStore(tmp_path/"events.db", g)
    a, b = RemoteEvents(), RemoteEvents()
    for _ in range(2):
        a.append(g.session_id, uuid4(), "context", "ok")
    first = a.export()
    store.ingest_gateway(g.session_id, first)
    for _ in range(5):
        a.append(g.session_id, uuid4(), "context", "ok")
    last = a.export()
    store.ingest_gateway(g.session_id, last)
    store.ingest_gateway(g.session_id, last)
    store.ingest_gateway(g.session_id, first)
    assert store.ingest_gateway(g.session_id, a.export(after=a.sequence)) == (str(a.stream_id), a.sequence)
    b.append(g.session_id, uuid4(), "request", "ok")
    store.ingest_gateway(g.session_id, b.export())
    rows, lost = store.snapshot()
    assert len(rows) == 6 and lost == 2
    assert {row["stream_id"] for row in rows} == {str(a.stream_id), str(b.stream_id)}
    with pytest.raises(ValueError):
        store.ingest_gateway(uuid4(), last)
    assert store.snapshot()[1] == 2


def test_collector_delivers_while_running(tmp_path, monkeypatch):
    import time
    from modern_harness.project_events import RemoteEvents
    from modern_harness.project_runtime import GatewayCollector
    g = grant()
    monkeypatch.setenv("HARNESS_PROJECT_RUNTIME", str(tmp_path))
    monkeypatch.setenv("HARNESS_PROJECT_SESSION_ID", str(g.session_id))
    monkeypatch.setenv("HARNESS_PROJECT_ID", str(g.project_id))
    monkeypatch.setenv("HARNESS_PROJECT_GENERATION_NUMBER", str(g.generation))
    remote = RemoteEvents()
    remote.append(g.session_id, uuid4(), "request", "started")
    def endpoint(request):
        assert request.headers["authorization"] == "Bearer fixture"
        if request.url.path.endswith("/events"):
            params = request.url.params
            return httpx.Response(200, json=remote.export(after=int(params.get("after", 0))))
        return httpx.Response(500)
    with httpx.Client(transport=httpx.MockTransport(endpoint)) as client:
        with GatewayCollector(client, "http://example.test/session", "fixture", interval=.01):
            store = EventStore(tmp_path/"events.db", g)
            until = time.monotonic() + 2
            while not store.snapshot()[0] and time.monotonic() < until:
                time.sleep(.01)
            assert store.snapshot()[0][0]["stage"] == "request"
    rows, lost = store.snapshot()
    assert sum(r["stage"]=="request" for r in rows) == 1 and lost == 0


def test_legacy_freeze_backup_rehearsal_and_thaw(monkeypatch, tmp_path):
    import importlib
    from modern_harness import knowledge as knowledge_module
    from modern_harness.project_access import LEGACY, ACTIVE
    from modern_harness.legacy_migration import restore_check
    legacy, admin = "legacy-key-not-production", "project-admin-not-production"
    monkeypatch.setenv("HARNESS_API_KEY", legacy)
    monkeypatch.setenv("HARNESS_PROJECT_ADMIN_KEY", admin)
    monkeypatch.setenv("MEMORY_DB", str(tmp_path/"memory.db"))
    monkeypatch.setenv("EMBED_DIM", "3")
    db = QdrantClient(":memory:")
    Knowledge = knowledge_module.Knowledge
    def embed(texts, query=False):
        return [{"index": n, "embedding": [1., 2., 3.],
                 "sparse": {"indices": [1], "values": [1.]}} for n in range(len(texts))]
    monkeypatch.setattr(knowledge_module, "Knowledge", lambda: Knowledge(db=db, embedder=embed))
    monkeypatch.setattr(db,"close",lambda:None)
    svc = importlib.reload(importlib.import_module("modern_harness.service"))
    prefix = "/internal/projects/"
    g = grant()
    with TestClient(svc.app) as client:
        token = client.post(prefix+"session", headers=auth(admin), json=g.model_dump(mode="json")).json()["api_key"]
        body = {"source":"fixture.cpp","fragments":[{"source":"fixture.cpp","text":"old"}]}
        assert client.put("/knowledge/source",headers=auth(legacy),json=body).status_code==200
        assert client.post("/memory",headers=auth(legacy),json={"scope":"old","note":"old"}).status_code==200
        scoped = {"source":"project.cpp","metadata":{"repository_id":str(g.repositories[0]),
                  "repository_name":"fixture","repository_root":"/fixture","relative_path":"project.cpp","digest":"a"*64},
                  "fragments":[{"source":"project.cpp","text":"new"}]}
        assert client.put("/knowledge/source",headers=auth(token),json=scoped).status_code==200
        assert client.post(prefix+"legacy-freeze",headers=auth(legacy)).status_code==403
        ACTIVE[LEGACY] = 1
        try:
            assert client.post(prefix+"legacy-freeze",headers=auth(admin)).json()["active_requests"]==1
            assert client.post(prefix+"legacy-backup",headers=auth(admin)).status_code==409
        finally:
            del ACTIVE[LEGACY]
        assert client.get("/memory/search",headers=auth(legacy)).status_code==503
        assert client.post("/mcp",headers=auth(legacy),json={}).status_code==503
        assert client.get("/health").status_code==200
        assert client.post("/knowledge/search",headers=auth(token),json={"query":"new"}).status_code==200
        manifest=client.post(prefix+"legacy-backup",headers=auth(admin)).json()
        assert list(manifest["collections"].values())==[1]
        assert manifest["files_verified"] and not manifest["restore_verified"]
        assert client.post(prefix+"legacy-backup",headers=auth(admin)).json()==manifest
        archive=tmp_path/"legacy-backups-v1"/manifest["backup"]
        receipt=restore_check(archive,tmp_path/"rehearsal")
        assert receipt["logical_restore_verified"] and not receipt["production_restore_verified"]
        assert client.get(prefix+"legacy-inventory",headers=auth(admin)).json()["state"]=="frozen"
        assert client.post(prefix+"legacy-thaw",headers=auth(admin)).json()["state"]=="open"
        assert client.get("/memory/search",headers=auth(legacy)).json()["total"]==1
        assert archive.exists()
    with (archive / "memory.sqlite").open("ab") as file:
        file.write(b"corrupt")
    with pytest.raises(RuntimeError):
        restore_check(archive,tmp_path/"rehearsal2")


def test_interrupted_reset_cannot_switch_to_delete(monkeypatch, tmp_path):
    from fastapi import HTTPException
    monkeypatch.setenv("MEMORY_DB", str(tmp_path/"memory.db"))
    g = grant()
    issue(g)
    generation = ProjectGeneration(project_id=g.project_id, generation=g.generation)
    def interrupted(_):
        raise RuntimeError("interrupted")
    with pytest.raises(RuntimeError):
        reset_generation(generation, remove=interrupted)
    with pytest.raises(HTTPException) as error:
        reset_generation(generation, delete=True, remove=lambda _: None)
    assert error.value.status_code == 409
    assert reset_generation(generation, remove=lambda _: None)["generation"] == 2


def test_project_capabilities_narrow_deployment_and_revision(tmp_path):
    from modern_harness.project_capabilities import Capabilities, project_config
    from modern_harness.project_registry import revision
    from modern_harness.worker_config import WorkerConfig
    cfg=WorkerConfig.model_validate({"server":{"gateway":"http://example.test:4000/v1",
        "knowledge":"http://example.test:8001","intelligence":True},"agent":{},
        "intelligence":{"task_context":True,"learning":True,"public_research":True}})
    root=tmp_path/"source"
    root.mkdir()
    registry=Registry(tmp_path/"registry")
    project=registry.create("fixture",root)
    narrow=project.model_copy(update={"capabilities":Capabilities(task_context=False,learning=False,
                public_research=False,notes=False,browser_check=False)})
    local, summary=project_config(cfg,narrow)
    assert not any(summary[k] for k in ("task_context","learning","public_research","notes","browser_check"))
    assert cfg.intelligence.task_context and not local.intelligence.task_context
    assert revision(cfg,project)!=revision(local,narrow)
    for policy in ({"deep_research":True},{"semantic_navigation":True},{"code_graph":True}):
        with pytest.raises(ValueError):
            project_config(cfg,project.model_copy(update={"capabilities":Capabilities(**policy)}))
    with pytest.raises(ValueError):
        Capabilities(public_research=False,deep_research=True)
    with pytest.raises(ValueError):
        Capabilities(browser_check=False,artifact_review=True)


def test_rank_relevance_uses_text_over_path():
    from modern_harness.context_policy import rank_relevant
    rows=[{"text":"class Other {}","source":"giraffe.cpp"},
          {"text":"Giraffe anatomy of skeletal structure.","source":"research"},
          {"text":"}","source":"giraffe.cpp"}]
    assert rank_relevant("giraffe anatomy",rows)==[rows[1],rows[0]]


def test_knowledge_collector_deduplicates_and_keeps_scope(tmp_path,monkeypatch):
    from modern_harness.project_runtime import KnowledgeCollector
    from modern_harness.project_events import Event
    g=grant()
    for key,value in {"HARNESS_PROJECT_RUNTIME":tmp_path,"HARNESS_PROJECT_SESSION_ID":g.session_id,
                      "HARNESS_PROJECT_ID":g.project_id,"HARNESS_PROJECT_GENERATION_NUMBER":g.generation}.items():
        monkeypatch.setenv(key,str(value))
    event=Event(producer="knowledge",component="knowledge",session_id=g.session_id,
                trace_id=uuid4(),stage="knowledge_search",outcome="completed",duration_ms=12)
    row={"id":3,**g.model_dump(include={"project_id","generation"},mode="json"),**event.model_dump(mode="json")}
    def endpoint(request):
        assert request.url.path=="/internal/projects/events"
        assert request.headers["authorization"]=="Bearer fixture"
        return httpx.Response(200,json={"events":[row] if int(request.url.params["after"])<3 else [],"known_lost":0})
    with httpx.Client(base_url="http://example.test",transport=httpx.MockTransport(endpoint)) as client:
        collector=KnowledgeCollector(client,"","fixture")
        collector._poll()
        collector._poll()
        collector.cursor={}
        collector._poll()
        assert len(collector.store.snapshot()[0])==1
        assert collector.store.snapshot()[0][0]["trace_id"]==str(event.trace_id)
        # A foreign row is rejected and creates an observable gap, not an import.
        row["session_id"]=str(uuid4())
        collector.cursor={}
        collector._poll()
        rows,_=collector.store.snapshot()
        assert [r["stage"] for r in rows]==["knowledge_search","knowledge_trace"]


def test_research_http_events_are_metadata_only():
    import asyncio
    from modern_harness.project_gateway import ResearchTraceHTTP
    events=[]
    async def run():
        async with httpx.AsyncClient(base_url="http://example.test",transport=httpx.MockTransport(
                lambda req:httpx.Response(200,json={"private":"payload"}))) as http:
            traced=ResearchTraceHTTP(http,lambda stage,outcome,**kw:events.append((stage,outcome,kw)))
            async with traced.stream("POST","/fetch",json={"url":"https://private.example.org"}) as response:
                await response.aread()
            with pytest.raises(RuntimeError):
                async with traced.stream("POST","/search",json={"query":"private"}):
                    raise RuntimeError("private")
    asyncio.run(run())
    assert [(stage,outcome) for stage,outcome,_ in events]==[
        ("research_http_fetch","started"),("research_http_fetch","completed"),
        ("research_http_search","started"),("research_http_search","failed")]
    assert "private" not in repr(events)
