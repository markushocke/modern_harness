"""Real scoped ASGI/SQLite/MCP workflow with a simulated local model.

These tests make no claim of actual multimodal model or browser quality.
"""
import asyncio
import hashlib
import json
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image,ImageDraw

from modern_harness.check_contracts import CheckResult
from modern_harness.goal_workflow import Change,GoalConflict,GoalStore,Attempt
from modern_harness.iteration_checks import CheckPolicy,SemanticRecipe,resolve,run_check
from modern_harness.intelligence_gateway import create_app,SESSION_PATH
from modern_harness.project_access import configure_routes,ScopedMiddleware
from modern_harness.project_namespace import ProjectGrant,project_storage_root
from modern_harness.semantic_contracts import Assessment,SemanticRecord,SemanticStart,proof
from modern_harness.semantic_review import REVIEW_NOTICE,CRITIC_NOTICE,ReviewRequest,TextEvidence,validate_assessment
from modern_harness.worker_mcp import build_mcp

KEY="test-service-key-not-production"
ADMIN="test-project-admin-not-production"
GATEWAY_ADMIN="test-gateway-admin-not-production"
PATH="/internal/projects/goal"


def auth(token):
    return {"Authorization":"Bearer "+token}


def fixture_policy(**kwargs):
    params={"id":"review","kind":"semantic","methods":("inspection",),"inputs":("artifact.txt",),
            "text_inputs":("artifact.txt",),"timeout_seconds":60,**kwargs}
    return CheckPolicy(recipes=(SemanticRecipe(**params),))


def prepared(store, descriptors=(), session=None, *, method="inspection", two_steps=False):
    state=store.apply(Change(revision=0,action="owner_set",objective="Show a readable status report with both state and an explanation."),owner=True)
    def apply(action,**data):
        nonlocal state
        state=store.apply(Change(revision=state.revision,action=action,**data),descriptors=descriptors,session=session)
    apply("reserve_model")
    criteria=[{"id":"C1","requirement":"Include clear status and explanation","acceptance":"Both are present in the report","method":method}]
    milestones=[{"id":"M1","deliverable":"Complete status report","criteria":["C1"],"check":"Inspect actual report"}]
    if two_steps:
        criteria.append({"id":"C2","requirement":"Show an actionable next step","acceptance":"Specific next action visible","method":method})
        milestones.append({"id":"M2","deliverable":"Final report","criteria":["C2"],"depends_on":["M1"],"check":"Inspect final artifact"})
    apply("proposal",proposal={"applicable":True,"vision":"Readable report with meaningful state and explanation","criteria":criteria,"milestones":milestones})
    apply("reserve_model");apply("critique",critique={"accepted":True})
    return state


def finding(verdict="supported", evidence=("T1",), criterion="C1"):
    return {"criterion":criterion,"verdict":verdict,"evidence":list(evidence),
            "observation":"Status and explanation are visible." if verdict=="supported" else "The report has no explanation.",
            **({} if verdict=="supported" else {"correction":"Add one concrete explanation of the status."})}


def test_policy_bounds_and_evidence_validation(tmp_path):
    policy=fixture_policy()
    resolved=resolve(policy,{},goal_workflow=True,browser_check=False)
    assert resolved.checks[0].executable is None and resolved.descriptors[0].semantic.text_count==1
    with pytest.raises(ValueError):
        resolve(policy,{},goal_workflow=False,browser_check=False)
    with pytest.raises(ValueError):
        fixture_policy(methods=("visual",))
    with pytest.raises(ValueError):
        fixture_policy(text_inputs=("secret.txt",))
    with pytest.raises(ValueError):
        fixture_policy(methods=("manual",))
    with pytest.raises(ValueError):
        CheckPolicy(recipes=(policy.recipes[0],policy.recipes[0].model_copy(update={"id":"other"})))
    with pytest.raises(ValueError):
        TextEvidence(text="fixture",digest="a"*64)
    state=prepared(GoalStore(tmp_path/"goal.db"),method="visual")
    with pytest.raises(ValueError,match="image"):
        validate_assessment(Assessment(findings=(finding(),)),state.proposal.criteria,{"T1"})
    with pytest.raises(ValueError,match="reference"):
        validate_assessment(Assessment(findings=(finding(evidence=("A3",)),)),state.proposal.criteria,{"A1"})
    with pytest.raises(ValueError,match="coverage"):
        validate_assessment(Assessment(findings=(finding(criterion="C2"),)),state.proposal.criteria,{"T1"})


def test_actual_mcp_gateway_and_knowledge_correction_and_critic(tmp_path,monkeypatch):
    """Use actual Knowledge route authentication and gateway, local files and MCP."""
    monkeypatch.setenv("MEMORY_DB",str(tmp_path/"memory.db"))
    root=tmp_path/"work";root.mkdir(); artifact=root/"artifact.txt"
    artifact.write_text("Status: pending")
    policy=resolve(fixture_policy(),{},goal_workflow=True,browser_check=False)
    g=ProjectGrant(project_id=uuid4(),generation=1,session_id=uuid4(),repositories=(uuid4(),),
                   goal_workflow=True,goal_checks=policy.descriptors,public_research=False,
                   live_research=False,deep_research=False,visual_research=False,artifact_review=False)
    app=FastAPI(); configure_routes(app,KEY,ADMIN); app.add_middleware(ScopedMiddleware)
    model_calls=[];mode=["revision"]
    with TestClient(app) as kc:
        token=kc.post("/internal/projects/session",json=g.model_dump(mode="json"),headers=auth(ADMIN)).json()["api_key"]
        store=GoalStore(project_storage_root()/g.namespace/"goal.db")
        prepared(store,policy.descriptors,g.session_id)
        async def knowledge(req):
            # Both real ASGI applications, no simulated state transition.
            r=kc.request(req.method,req.url.raw_path.decode(),headers=dict(req.headers),content=req.content)
            return httpx.Response(r.status_code,content=r.content,headers={"Content-Type":"application/json"})
        async def model(req):
            body=json.loads(req.content); assert body["model"]=="coding" and req.url.path=="/v1/chat/completions"
            notice=body["messages"][0]["content"]; assert notice in (REVIEW_NOTICE,CRITIC_NOTICE)
            payload=json.loads(body["messages"][1]["content"])
            assert payload["texts_untrusted"][0]["text"]==artifact.read_text() and "path" not in payload["texts_untrusted"][0]
            assert "initial_review_untrusted" not in payload
            model_calls.append(notice)
            verdict="revise" if mode[0]=="revision" or mode[0]=="critic" and notice==CRITIC_NOTICE else "supported"
            decision={"findings":[finding(verdict)]}
            return httpx.Response(200,json={"choices":[{"finish_reason":"stop","message":{"content":json.dumps(decision)}}],
                                            "usage":{"prompt_tokens":100,"completion_tokens":50}})
        with TestClient(create_app(key=KEY,admin_key=GATEWAY_ADMIN,models="coding",knowledge_transport=httpx.MockTransport(knowledge),
                                   upstream_transport=httpx.MockTransport(model))) as gw:
            scope={"repositories":[str(g.repositories[0])],"model":"coding","context":65536,"output":8192}
            r=gw.post(SESSION_PATH,json=scope,headers={**auth(GATEWAY_ADMIN),"X-Harness-Project-Session":token})
            assert r.status_code==200,r.text
            gateway_token=r.json()["api_key"]
            class Worker:
                def selected(self):return SimpleNamespace(cwd=root)
                def read(self,method,path,**kwargs):
                    resp=kc.request(method,path,headers=auth(token),**kwargs); resp.raise_for_status();return resp.json()
            def reviewer(payload,timeout):
                resp=gw.post(SESSION_PATH+"/semantic-review",json=payload.model_dump(mode="json"),headers=auth(gateway_token))
                assert resp.status_code==200,resp.text
                return SemanticRecord.model_validate(resp.json())
            async def scenario():
                mcp=build_mcp(Worker(),goal_workflow=True,goal_checks=policy,semantic_review=reviewer)
                for expected,stage in (("needs_revision","revision"),("needs_revision","critic"),("reported","positive")):
                    mode[0]=stage
                    if stage!="revision": artifact.write_text("Status: ready\nExplanation: all checks ran.\n"+stage)
                    before=store.read()
                    await mcp.call_tool("goal_progress",{"revision":before.revision,"milestone":"M1","outcome":"reported",
                                        "observation":"Ready for review","next_action":"Inspect actual report"})
                    result=store.read()
                    assert result.attempts[-1].outcome==expected
                    if expected=="needs_revision":
                        assert "C1:" in result.attempts[-1].observation and "Add one concrete explanation" in result.attempts[-1].next_action
                    record=result.check_runs[-1].semantic
                    assert record.finish.assessment.findings[0].criterion=="C1" and record.start.snapshot
                    assert record.digest==result.check_runs[-1].results[0].execution_digest
                    assert result.check_runs[-1].results[0].reason==("completed" if expected=="reported" else "semantic_revision")
                    assert record.finish.calls==(1 if stage=="revision" else 2)
                    assert store.read().next_milestone()==("M1" if expected=="needs_revision" else None)
                assert store.read().status()=="awaiting_validation" and not store.read().reviews
                assert store.read().semantic_calls_reserved==6
            asyncio.run(scenario())
            assert model_calls==[REVIEW_NOTICE,REVIEW_NOTICE,CRITIC_NOTICE,REVIEW_NOTICE,CRITIC_NOTICE]
            # Raw artifacts must never appear in event export or durable goal
            # documents; only small criterion-level observations are stored.
            events=gw.get(SESSION_PATH+"/events",headers=auth(gateway_token)).json()["events"]
            assert {e["stage"] for e in events}>={"semantic_assess","semantic_critic","semantic_review"}
            assert artifact.read_text() not in json.dumps(events) and artifact.read_text() not in store.read().model_dump_json()
            assert gw.post(SESSION_PATH+"/semantic-review",json={},headers=auth(KEY)).status_code==403


def test_scope_mac_replay_and_fabricated_pass_rejected(tmp_path,monkeypatch):
    monkeypatch.setenv("MEMORY_DB",str(tmp_path/"memory.db"))
    d=resolve(fixture_policy(),{},goal_workflow=True,browser_check=False).descriptors
    g=ProjectGrant(project_id=uuid4(),generation=1,session_id=uuid4(),repositories=(uuid4(),),goal_workflow=True,goal_checks=d)
    app=FastAPI();configure_routes(app,KEY,ADMIN);app.add_middleware(ScopedMiddleware)
    with TestClient(app) as c:
        token=c.post("/internal/projects/session",json=g.model_dump(mode="json"),headers=auth(ADMIN)).json()["api_key"]
        store=GoalStore(project_storage_root()/g.namespace/"goal.db"); state=prepared(store,d,g.session_id)
        def action(command,signature=None):
            return c.post(PATH,json=command.model_dump(mode="json",exclude_none=True),headers={**auth(token),
                            **({"X-Harness-Goal-Review-Proof":signature} if signature else {})})
        state=store.apply(Change(revision=state.revision,action="check_start",check_milestone="M1"),descriptors=d,session=g.session_id)
        run=state.check_runs[-1]
        start=Change(revision=state.revision,action="semantic_start",semantic_start=SemanticStart(run_id=run.id,check_id=d[0].id,
                     snapshot="b"*64,evidence_digest="c"*64))
        assert action(start).status_code==403
        assert action(start,proof(KEY,g.model_copy(update={"session_id":uuid4()}),start)).status_code==403
        fake=CheckResult(id=d[0].id,digest=d[0].digest,kind="semantic",outcome="passed",reason="completed",duration_ms=1,
                         snapshot="b"*64,execution_digest="c"*64)
        complete=Change(revision=state.revision,action="check_finish",check_finish={"run_id":run.id,"results":[fake]})
        assert action(complete).status_code==409
        assert action(start,proof(KEY,g,start)).status_code==200
        assert action(start,proof(KEY,g,start)).status_code==409
        state=store.read()
        finish=Change(revision=state.revision,action="semantic_finish",semantic_finish={"run_id":run.id,"check_id":d[0].id,
                      "assessment":{"findings":[finding()]},"reason":"reviewed","calls":2})
        assert action(finish).status_code==403
        assert action(finish,proof(KEY,g,finish)).status_code==200
        complete=complete.model_copy(update={"revision":store.read().revision})
        assert action(complete).status_code==409  # wrong receipt digest
        assert store.read().semantic_calls_reserved==2


def test_final_semantic_criteria_cross_milestone(tmp_path):
    d=resolve(fixture_policy(),{},goal_workflow=True,browser_check=False).descriptors[0]
    state=prepared(GoalStore(tmp_path/"goal.db"),two_steps=True)
    assert [c.id for c in state.semantic_criteria(d,"M1")]==["C1"]
    assert [c.id for c in state.semantic_criteria(d,"M2")]==["C1","C2"]


def test_worker_rejects_input_mutation_and_missing_artifact(tmp_path):
    item=resolve(fixture_policy(),{},goal_workflow=True,browser_check=False).checks[0]
    artifact=tmp_path/"artifact.txt"
    def review(payload,timeout):
        artifact.write_text("changed during review")
        return SemanticRecord(start={"run_id":payload.run_id,"check_id":payload.check_id,"snapshot":payload.snapshot,
                              "evidence_digest":payload.evidence_digest},criteria=("C1",),finish={"run_id":payload.run_id,
                              "check_id":payload.check_id,"assessment":{"findings":[finding()]},"calls":2,"reason":"reviewed"})
    assert run_check(item,tmp_path,semantic=review,run_id=uuid4()).reason=="input_unavailable"
    artifact.write_text("Status ready and explanation here")
    assert run_check(item,tmp_path,semantic=review,run_id=uuid4()).reason=="input_changed"
    assert run_check(item,tmp_path).reason=="semantic_unavailable"


def test_vision_recipe_fresh_capture_and_image_binding(tmp_path,monkeypatch):
    import sys
    from pathlib import Path
    from modern_harness import iteration_checks as checks
    (tmp_path/"index.html").write_text("<html>test</html>")
    recipe=fixture_policy(methods=("visual",),inputs=("index.html",),text_inputs=(),entry="index.html",times_ms=(0,1000),
                          vision_alias="vision",width=320,height=240)
    with pytest.raises(ValueError):
        resolve(recipe,{"chromium":sys.executable},goal_workflow=True,browser_check=False)
    item=resolve(recipe,{"chromium":sys.executable},goal_workflow=True,browser_check=True).checks[0]
    def capture(argv,cwd,timeout,**kwargs):
        assert "--deterministic" in argv and "--no-sandbox" not in argv
        folder=Path(argv[5]); rows=[]
        for i,t in enumerate((0,1000),1):
            im=Image.new("RGB",(320,240),"white"); ImageDraw.Draw(im).rectangle((i*10,20,100,100),fill="black")
            path=folder/f"view-{i}.png";im.save(path)
            rows.append({"file":path.name,"time_ms":t,"sha256":hashlib.sha256(path.read_bytes()).hexdigest()})
        (folder/"capture.json").write_text(json.dumps({"schema":1,"clock":"playwright_virtual_time","webgl_available":True,
                    "functional_animation_verified":False,"captures":rows}))
        return {"exit_code":0,"termination":None,"output_sha256":"a"*64}
    monkeypatch.setattr(checks,"execute",capture)
    def review(payload,timeout):
        assert len(payload.views)==2 and not payload.texts and payload.views[0].digest!=payload.views[1].digest
        return SemanticRecord(start={"run_id":payload.run_id,"check_id":payload.check_id,"snapshot":payload.snapshot,
                              "evidence_digest":payload.evidence_digest},criteria=("C1",),finish={"run_id":payload.run_id,
                              "check_id":payload.check_id,"assessment":{"findings":[finding(evidence=("A1","A2"))]},"calls":2,"reason":"reviewed"})
    value=run_check(item,tmp_path,semantic=review,run_id=uuid4())
    assert value.outcome=="passed" and value.snapshot and value.execution_digest
    assert not list(tmp_path.glob(".harness-check-*"))


def test_vision_gateway_incomplete_critic_and_only_approved_model(tmp_path):
    import base64,io,sys
    from modern_harness.artifact_review import CaptureView
    policy=resolve(fixture_policy(methods=("visual",),inputs=("index.html",),text_inputs=(),entry="index.html",times_ms=(0,),
                                   vision_alias="vision"),{"chromium":sys.executable},goal_workflow=True,browser_check=True)
    g=ProjectGrant(project_id=uuid4(),generation=1,session_id=uuid4(),repositories=(uuid4(),),goal_workflow=True,
                   goal_checks=policy.descriptors,live_research=False,public_research=False)
    store=GoalStore(tmp_path/"goal.db");state=prepared(store,policy.descriptors,g.session_id,method="visual")
    state=store.apply(Change(revision=state.revision,action="check_start",check_milestone="M1"),descriptors=policy.descriptors,session=g.session_id)
    wire=[]
    async def knowledge(req):
        if req.url.path=="/internal/projects/scope":
            return httpx.Response(200,json=g.model_dump(mode="json"))
        if req.method=="GET":return httpx.Response(200,json={"goal":store.read().view()})
        change=Change.model_validate_json(req.content)
        verified=req.headers.get("x-harness-goal-review-proof")==proof(KEY,g,change)
        return httpx.Response(200,json={"goal":store.apply(change,descriptors=g.goal_checks,session=g.session_id,reviewer=verified).view()})
    async def model(req):
        body=json.loads(req.content);wire.append(body)
        assert body["model"]=="vision"
        content=body["messages"][1]["content"]
        assert any(p["type"]=="image_url" and p["image_url"]["url"].startswith("data:image/jpeg;base64,") for p in content)
        assert json.loads(content[0]["text"])["views"]==[{"id":"A1","time_ms":0}]
        if body["messages"][0]["content"]==CRITIC_NOTICE:
            return httpx.Response(200,json={"choices":[{"finish_reason":"length","message":{"content":""}}]})
        return httpx.Response(200,json={"choices":[{"finish_reason":"stop","message":{"content":json.dumps({"findings":[finding(evidence=("A1",))]})}}]})
    scope={"repositories":[str(g.repositories[0])],"model":"coding","context":65536,"output":8192}
    headers={**auth(GATEWAY_ADMIN),"X-Harness-Project-Session":"mh-project-"+"A"*43}
    with TestClient(create_app(key=KEY,admin_key=GATEWAY_ADMIN,models="coding",knowledge_transport=httpx.MockTransport(knowledge),upstream_transport=httpx.MockTransport(model))) as c:
        assert c.post(SESSION_PATH,json=scope,headers=headers).status_code==403
    with TestClient(create_app(key=KEY,admin_key=GATEWAY_ADMIN,models="coding,vision",knowledge_transport=httpx.MockTransport(knowledge),upstream_transport=httpx.MockTransport(model))) as c:
        reply=c.post(SESSION_PATH,json=scope,headers=headers);assert reply.status_code==200
        token=reply.json()["api_key"]
        stream=io.BytesIO();Image.new("RGB",(320,240),"skyblue").save(stream,format="JPEG");raw=stream.getvalue()
        view=CaptureView(data=base64.b64encode(raw).decode(),digest=hashlib.sha256(raw).hexdigest(),width=320,height=240)
        payload=ReviewRequest(run_id=state.check_runs[-1].id,check_id="review",snapshot="d"*64,views=(view,))
        invalid=payload.model_dump(mode="json");invalid["run_id"]=str(uuid4())
        assert c.post(SESSION_PATH+"/semantic-review",json=invalid,headers=auth(token)).status_code==409
        assert not wire and store.read().semantic_calls_reserved==0
        response=c.post(SESSION_PATH+"/semantic-review",json=payload.model_dump(mode="json"),headers=auth(token))
        assert response.status_code==200,response.text
        record=SemanticRecord.model_validate(response.json())
        assert record.outcome==("incomplete","semantic_incomplete") and record.finish.calls==2 and record.finish.reason=="model_invalid"
        assert len(wire)==2 and store.read().semantic_calls_reserved==2
        assert view.data not in store.read().model_dump_json()
        # Retry the same reserved run cannot launch another inference.
        assert c.post(SESSION_PATH+"/semantic-review",json=payload.model_dump(mode="json"),headers=auth(token)).status_code==409
        assert len(wire)==2


def test_negative_review_requires_changed_evidence_before_retry(tmp_path):
    d=resolve(fixture_policy(),{},goal_workflow=True,browser_check=False).descriptors
    writer=uuid4();store=GoalStore(tmp_path/"goal.db");state=prepared(store,d,writer)
    def apply(action,**data):
        return store.apply(Change(revision=store.read().revision,action=action,**data),descriptors=d,session=writer,reviewer=True)
    run=apply("check_start",check_milestone="M1").check_runs[-1]
    start=SemanticStart(run_id=run.id,check_id=d[0].id,snapshot="b"*64,evidence_digest="c"*64)
    apply("semantic_start",semantic_start=start)
    state=apply("semantic_finish",semantic_finish={"run_id":run.id,"check_id":d[0].id,"reason":"reviewed","calls":1,
                                               "assessment":{"findings":[finding("revise")]}})
    record=state.check_runs[-1].semantic
    apply("check_finish",check_finish={"run_id":run.id,"results":[CheckResult(id=d[0].id,digest=d[0].digest,kind="semantic",
        outcome="failed",reason="semantic_revision",duration_ms=1,snapshot=start.snapshot,execution_digest=record.digest)]})
    apply("progress",attempt=Attempt(milestone="M1",outcome="needs_revision",observation="A discrepancy remains",next_action="Correct report",check_run=run.id))
    retry=apply("check_start",check_milestone="M1").check_runs[-1]
    with pytest.raises(GoalConflict,match="Change the artifact"):
        apply("semantic_start",semantic_start=start.model_copy(update={"run_id":retry.id}))
    assert store.read().semantic_calls_reserved==2
    apply("semantic_start",semantic_start=start.model_copy(update={"run_id":retry.id,"snapshot":"e"*64}))
    assert store.read().semantic_calls_reserved==4
