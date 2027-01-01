"""Adaptive capture contract, real scoped state/MCP/gateway, simulated model/browser.

Actual native-sandboxed rendering and model grounding require project qualify --vision.
"""
import asyncio
import base64
import hashlib
import io
import json
from pathlib import Path
import random
import sys
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from modern_harness.check_contracts import ADAPTIVE_VISUAL_ID, CheckResult
from modern_harness.goal_workflow import Change, GoalConflict, GoalStore, Attempt
from modern_harness.iteration_checks import (AdaptiveVisualPlan, CheckPolicy, SemanticRecipe,
    ResolvedPolicy, resolve, run_reserved)
from modern_harness.project_capabilities import Capabilities
from modern_harness.project_namespace import ProjectGrant, project_storage_root
from modern_harness.project_access import configure_routes, ScopedMiddleware
from modern_harness.intelligence_gateway import create_app, SESSION_PATH
from modern_harness.semantic_contracts import SemanticRecord
from modern_harness.semantic_review import REVIEW_NOTICE, CRITIC_NOTICE
from modern_harness.worker_mcp import build_mcp
from modern_harness.vision_probe import challenge, probe
from modern_harness.qualification import summarize
from test_semantic_review import auth, prepared, finding, KEY, ADMIN, GATEWAY_ADMIN


def runtime():
    return resolve(CheckPolicy(), {"chromium":sys.executable}, goal_workflow=True,
                   browser_check=True,adaptive_vision_alias="coding")


def plan(**overrides):
    return AdaptiveVisualPlan(**{"entry":"scene.html","inputs":("scene.html","assets/style.css"),
        "times_ms":(0,2000),"width":320,"height":240,**overrides})


def test_owner_scope_and_capture_plan():
    with pytest.raises(ValueError):
        Capabilities(adaptive_visual=True)
    with pytest.raises(ValueError):
        resolve(CheckPolicy(),{},goal_workflow=True,browser_check=True,adaptive_vision_alias="coding")
    with pytest.raises(ValueError):
        resolve(CheckPolicy(recipes=(SemanticRecipe(id="owner",kind="semantic",methods=("inspection",),
                 inputs=("a.txt",),text_inputs=("a.txt",)),)),{"chromium":sys.executable},
                 goal_workflow=True,browser_check=True,adaptive_vision_alias="coding")
    for args in ({"entry":"/etc/passwd"}, {"inputs":("scene.html","../secret")},
                 {"inputs":("scene.html",".env")}, {"times_ms":(2000,0)}, {"times_ms":(0,60001)},
                 {"vision_alias":"other"}, {"command":"bad"}, {"inputs":("scene.html","scene.html")}):
        with pytest.raises(ValueError):
            plan(**args)
    item=runtime().adaptive.bind(plan())
    assert item.descriptor.id==ADAPTIVE_VISUAL_ID
    scope=dict(project_id=uuid4(),generation=1,session_id=uuid4(),repositories=(uuid4(),))
    with pytest.raises(ValueError):
        ProjectGrant(**scope,adaptive_vision_alias="coding")
    with pytest.raises(ValueError):
        ProjectGrant(**scope,goal_workflow=True,goal_checks=(item.descriptor,))
    with pytest.raises(ValueError):
        ProjectGrant(**scope,goal_workflow=True,adaptive_vision_alias="coding",read_only=True)


def test_server_requires_dynamic_reservation_and_signed_result(tmp_path):
    store=GoalStore(tmp_path/"goal.db")
    state=prepared(store,method="visual")
    session=uuid4()
    item=runtime().adaptive.bind(plan())
    def change(action,**data):
        return store.apply(Change(revision=store.read().revision,action=action,**data),
                           session=session,adaptive_vision_alias="coding")
    attempt=Attempt(milestone="M1",outcome="reported",observation="ready",next_action="review")
    with pytest.raises(GoalConflict):
        change("progress",attempt=attempt)
    with pytest.raises(GoalConflict):
        change("check_start",check_milestone="M1")
    wrong=item.descriptor.model_copy(update={"semantic":item.descriptor.semantic.model_copy(update={"vision_alias":"other"})})
    with pytest.raises(GoalConflict):
        change("check_start",check_milestone="M1",adaptive_check=wrong)
    run=change("check_start",check_milestone="M1",adaptive_check=item.descriptor).check_runs[-1]
    result=CheckResult(id=item.descriptor.id,digest=item.descriptor.digest,kind="semantic",outcome="passed",
                       reason="completed",duration_ms=1,snapshot="a"*64,execution_digest="b"*64)
    with pytest.raises(GoalConflict,match="receipt"):
        change("check_finish",check_finish={"run_id":run.id,"results":[result]})
    with pytest.raises(GoalConflict):
        change("progress",attempt=attempt)


def test_snapshot_isolated_from_live_tree_and_rejects_changes(tmp_path,monkeypatch):
    from modern_harness import iteration_checks as checks
    (tmp_path/"scene.html").write_text("current")
    (tmp_path/"assets").mkdir(); (tmp_path/"assets/style.css").write_text("style")
    (tmp_path/"not-enrolled.txt").write_text("secret")
    item=runtime().adaptive.bind(plan())
    policy=ResolvedPolicy(checks=(item,))
    def fake(item,root,**kwargs):
        assert root!=tmp_path and (root/"scene.html").read_text()=="current"
        assert not (root/"not-enrolled.txt").exists()
        assert (root/"assets/style.css").read_text()=="style"
        (tmp_path/"scene.html").write_text("changed")
        return CheckResult(id=item.descriptor.id,digest=item.descriptor.digest,kind="semantic",
                           outcome="incomplete",reason="semantic_unavailable",duration_ms=1)
    monkeypatch.setattr(checks,"run_check",fake)
    assert run_reserved(policy,policy.descriptors,tmp_path)[0].reason=="input_changed"
    assert not list(tmp_path.glob(".harness-snapshot-*"))
    (tmp_path/"assets/style.css").unlink()
    (tmp_path/"assets/style.css").symlink_to(tmp_path/"not-enrolled.txt")
    assert run_reserved(policy,policy.descriptors,tmp_path)[0].reason=="input_unavailable"


def test_adaptive_mcp_gateway_correction_and_final_receipt(tmp_path,monkeypatch):
    from modern_harness import iteration_checks as checks
    monkeypatch.setenv("MEMORY_DB",str(tmp_path/"memory.db"))
    root=tmp_path/"work";root.mkdir(); artifact=root/"scene.html";artifact.write_text("before")
    (root/"assets").mkdir();(root/"assets/style.css").write_text("style")
    policy=runtime();calls=[];captures=[]
    grant=ProjectGrant(project_id=uuid4(),generation=1,session_id=uuid4(),repositories=(uuid4(),),
        goal_workflow=True,adaptive_vision_alias="coding",public_research=False,live_research=False)
    def capture(argv,cwd,timeout,**kwargs):
        assert cwd!=root and argv[4]=="scene.html" and "--no-sandbox" not in argv
        assert (cwd/"scene.html").read_text()==artifact.read_text()
        folder=Path(argv[5]);times=tuple(map(int,argv[argv.index("--times-ms")+1:]));rows=[]
        captures.append(times)
        for i,t in enumerate(times,1):
            im=Image.new("RGB",(320,240),"white")
            ImageDraw.Draw(im).rectangle((10,20,60+i*20,120),fill="black" if artifact.read_text()=="before" else "blue")
            p=folder/f"view-{i}.png";im.save(p)
            rows.append({"file":p.name,"time_ms":t,"sha256":hashlib.sha256(p.read_bytes()).hexdigest()})
        (folder/"capture.json").write_text(json.dumps({"schema":1,"clock":"playwright_virtual_time",
            "webgl_available":True,"functional_animation_verified":False,"captures":rows}))
        return {"exit_code":0,"termination":None,"output_sha256":"a"*64}
    monkeypatch.setattr(checks,"execute",capture)
    app=FastAPI();configure_routes(app,KEY,ADMIN);app.add_middleware(ScopedMiddleware)
    with TestClient(app) as kc:
        token=kc.post("/internal/projects/session",json=grant.model_dump(mode="json"),headers=auth(ADMIN)).json()["api_key"]
        store=GoalStore(project_storage_root()/grant.namespace/"goal.db")
        prepared(store,method="visual")
        async def knowledge(req):
            r=kc.request(req.method,req.url.raw_path.decode(),headers=dict(req.headers),content=req.content)
            return httpx.Response(r.status_code,content=r.content,headers={"Content-Type":"application/json"})
        async def model(req):
            body=json.loads(req.content);assert body["model"]=="coding"
            content=body["messages"][1]["content"];metadata=json.loads(content[0]["text"])
            assert metadata["views"]==[{"id":f"A{i}","time_ms":t} for i,t in enumerate(captures[-1],1)]
            assert len([p for p in content if p["type"]=="image_url"])==len(captures[-1])
            assert "scene.html" not in json.dumps(metadata) and not metadata["texts_untrusted"]
            calls.append(body["messages"][0]["content"])
            verdict="revise" if artifact.read_text()=="before" else "supported"
            return httpx.Response(200,json={"choices":[{"finish_reason":"stop",
                "message":{"content":json.dumps({"findings":[finding(verdict,evidence=("A1",))]})}}]})
        with TestClient(create_app(key=KEY,admin_key=GATEWAY_ADMIN,models="coding",
                knowledge_transport=httpx.MockTransport(knowledge),upstream_transport=httpx.MockTransport(model))) as gw:
            scope={"repositories":[str(grant.repositories[0])],"model":"coding","context":65536,"output":8192}
            r=gw.post(SESSION_PATH,json=scope,headers={**auth(GATEWAY_ADMIN),"X-Harness-Project-Session":token})
            assert r.status_code==200,r.text
            gateway_token=r.json()["api_key"]
            class Worker:
                def selected(self):return SimpleNamespace(cwd=root)
                def read(self,method,path,**kwargs):
                    resp=kc.request(method,path,headers=auth(token),**kwargs);resp.raise_for_status();return resp.json()
            def reviewer(payload,timeout):
                resp=gw.post(SESSION_PATH+"/semantic-review",json=payload.model_dump(mode="json"),headers=auth(gateway_token))
                assert resp.status_code==200,resp.text
                return SemanticRecord.model_validate(resp.json())
            async def scenario():
                mcp=build_mcp(Worker(),goal_workflow=True,goal_checks=policy,semantic_review=reviewer)
                schema=next(t.inputSchema for t in await mcp.list_tools() if t.name=="goal_progress")
                assert "visual_plan" in schema["properties"]
                for times,expected in (((0,2000),"needs_revision"),((500,3000),"reported")):
                    await mcp.call_tool("goal_progress",{"revision":store.read().revision,"milestone":"M1",
                        "outcome":"reported","observation":"Ready","next_action":"Review",
                        "visual_plan":plan(times_ms=times).model_dump(mode="json")})
                    result=store.read()
                    assert result.attempts[-1].outcome==expected
                    assert result.check_runs[-1].checks[0].semantic.times_ms==times
                    assert result.check_runs[-1].semantic.finish.assessment
                    if expected=="needs_revision":
                        assert "C1:" in result.attempts[-1].next_action
                    artifact.write_text("corrected")
                assert store.read().status()=="awaiting_validation" and not store.read().reviews
            asyncio.run(scenario())
            assert calls==[REVIEW_NOTICE,REVIEW_NOTICE,CRITIC_NOTICE]
            assert captures==[(0,2000),(500,3000)]


def test_browser_to_model_probe_uses_transformed_image():
    rng=random.Random(23)
    samples=[challenge(rng),challenge(rng)];calls=[]
    def capture(image):
        # Fixture models a screenshot transformation, not a real browser.
        im=Image.open(io.BytesIO(base64.b64decode(image)));im.putpixel((0,0),(0,0,0))
        out=io.BytesIO();im.save(out,format="PNG")
        return base64.b64encode(out.getvalue()).decode()
    def model(req):
        body=json.loads(req.content);png=body["messages"][0]["content"][1]["image_url"]["url"].split(",",1)[1]
        image,expected=samples[len(calls)];assert png==capture(image) and png!=image
        calls.append(png)
        return httpx.Response(200,json={"choices":[{"finish_reason":"stop","message":{"content":json.dumps(expected)}}]})
    result=asyncio.run(probe("http://gateway.example/v1","fixture","coding",rng=random.Random(23),
                              transport=httpx.MockTransport(model),capture=capture))
    assert result["image_grounding_verified"] and result["browser_capture_verified"] and not result["domain_quality_verified"]
    assert len(calls)==2
    def fail(_):raise ValueError("capture failed")
    result=asyncio.run(probe("http://gateway.example/v1","fixture","coding",rng=random.Random(23),
                              transport=httpx.MockTransport(lambda r:pytest.fail("must not invoke model")),capture=fail))
    assert not result["image_grounding_verified"] and not result["browser_capture_verified"]


def test_qualification_requires_both_browser_captures_and_grounding():
    rows=[]
    def event(producer,stage,component="knowledge",span=None,parent=None):
        rows.append(dict(producer=producer,stage=stage,component=component,outcome="completed",
                         trace_id="trace",span_id=span,parent_span_id=parent))
    event("worker","sandbox_lifetime","nono")
    event("sandbox_mcp","list_repositories")
    event("sandbox_mcp","statistics",span="stats")
    event("knowledge","GET_statistics",parent="stats")
    event("nono_audit_observed","session_end","nono")
    store=SimpleNamespace(snapshot=lambda **kw:(rows,0))
    assert summarize(store,uuid4(),0,(),vision=True)["status"]=="incomplete"
    event("sandbox_internal","vision_capture","browser");event("sandbox_internal","vision_grounding","browser")
    assert summarize(store,uuid4(),0,(),vision=True)["status"]=="incomplete"
    event("sandbox_internal","vision_capture","browser")
    assert summarize(store,uuid4(),0,(),vision=True)["status"]=="passed"


def test_final_regression_requires_fresh_visual_observation(tmp_path):
    from test_goal_workflow import qualified
    store=GoalStore(tmp_path/"goal.db")
    state=qualified(store)
    assert state.needs_adaptive_visual("M1")
    assert state.needs_adaptive_visual("M2")  # final itself is functional
    assert not state.needs_adaptive_visual("unknown")
    with pytest.raises(GoalConflict):
        state.resolve_checks((),"M2","coding")
    assert state.resolve_checks((),"M2","coding",runtime().adaptive.bind(plan()).descriptor)



def test_browser_failure_detail_survives_qualification_without_raw_stderr():
    from modern_harness.html_capture import CaptureFailure
    def capture(_):
        raise CaptureFailure("browser_launch_failed","private fixture /path",
                             detail="crashpad_database_unavailable")
    result=asyncio.run(probe("http://gateway.example/v1","fixture","coding",rng=random.Random(23),
                              transport=httpx.MockTransport(lambda r:pytest.fail("must not invoke model")),capture=capture))
    assert not result["image_grounding_verified"]
    assert all(r["browser_detail"]=="crashpad_database_unavailable" for r in result["samples"])
    assert "private fixture" not in json.dumps(result)



def test_capture_failure_reads_only_allowed_category(tmp_path,monkeypatch):
    from modern_harness import verification
    from modern_harness.vision_probe import capture_challenge
    from modern_harness.html_capture import CaptureFailure
    detail=["crashpad_database_unavailable"]
    def execute(argv,cwd,timeout,**kwargs):
        out=Path(argv[5])
        (out/"capture-failure.json").write_text(json.dumps({"reason":"browser_launch_failed","detail":detail[0]}))
        return {"exit_code":1,"termination":None}
    monkeypatch.setattr(verification,"execute",execute)
    image,_=challenge(random.Random(23))
    with pytest.raises(CaptureFailure) as failure:
        capture_challenge(image,tmp_path,"/fixture/browser")
    assert failure.value.detail=="crashpad_database_unavailable"
    detail[0]="/private/raw/path"
    with pytest.raises(CaptureFailure) as failure:
        capture_challenge(image,tmp_path,"/fixture/browser")
    assert failure.value.detail is None
