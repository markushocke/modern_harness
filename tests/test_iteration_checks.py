"""Actual local command measurements, synthetic images, and scoped state gates.

These tests do not start a deployed nono or Chromium.
"""
import asyncio
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
import sys
from uuid import uuid4

import pytest
from PIL import Image, ImageDraw

from modern_harness.check_contracts import CheckResult, MAX_CHECK_RUNS
from modern_harness.goal_workflow import Change, GoalConflict, GoalStore, Attempt
from modern_harness.iteration_checks import (
    CheckPolicy, BrowserRecipe, CommandRecipe, resolve, run_check, image_metrics,
)
from modern_harness.worker_mcp import build_mcp


def command_policy(root, *, junit=False):
    return CheckPolicy(recipes=(CommandRecipe(id="test",kind="command",methods=("functional",),
        inputs=("check.py","artifact.txt"),tool="python3",
        args=("check.py","{junit}") if junit else ("check.py",),junit=junit,timeout_seconds=10),))


def resolved(root, *, junit=False):
    return resolve(command_policy(root,junit=junit),{"python3":sys.executable},
                   goal_workflow=True,browser_check=True)


def write_command(root, script, artifact="ready"):
    (root/"check.py").write_text(script)
    (root/"artifact.txt").write_text(artifact)


def test_owner_policy_and_actual_command_observation(tmp_path,monkeypatch):
    write_command(tmp_path,"import os,sys,pathlib\nassert 'HARNESS_API_KEY' not in os.environ\nsys.exit(0 if pathlib.Path('artifact.txt').read_text()=='ready' else 1)")
    monkeypatch.setenv("HARNESS_API_KEY","test-only-secret")
    policy=command_policy(tmp_path)
    with pytest.raises(ValueError):
        resolve(policy,{},goal_workflow=True,browser_check=True)
    with pytest.raises(ValueError):
        resolve(policy,{"python3":sys.executable},goal_workflow=False,browser_check=True)
    item=resolved(tmp_path).checks[0]
    value=run_check(item,tmp_path)
    assert value.outcome=="passed" and value.snapshot and value.execution_digest
    (tmp_path/"artifact.txt").write_text("broken")
    failure=run_check(item,tmp_path)
    assert failure.outcome=="failed" and failure.reason=="exit_nonzero" and failure.snapshot!=value.snapshot
    (tmp_path/"check.py").write_text("from pathlib import Path\nPath('artifact.txt').write_text('modified')")
    changed=run_check(item,tmp_path)
    assert changed.outcome=="incomplete" and changed.reason=="input_changed"
    assert not list(tmp_path.glob(".harness-check-*"))


def test_junit_failure_counts_and_fresh_report(tmp_path):
    write_command(tmp_path,"import sys\nfrom pathlib import Path\nPath(sys.argv[1]).write_text('<testsuite tests=\"1\" failures=\"1\"><testcase><failure/></testcase></testsuite>')\nsys.exit(1)")
    item=resolved(tmp_path,junit=True).checks[0]
    r=run_check(item,tmp_path)
    assert (r.outcome,r.reason,r.tests,r.failures)==("failed","junit_failed",1,1)
    (tmp_path/"check.py").write_text("pass")
    assert run_check(item,tmp_path).reason=="junit_missing"
    (tmp_path/"check.py").write_text("import sys\nfrom pathlib import Path\nPath(sys.argv[1]).write_text('<testsuite tests=\"1\"><testcase/></testsuite>')")
    assert run_check(item,tmp_path).outcome=="passed"


def fixture_frames(folder, mode="loop"):
    width,height=320,240
    rows=[]
    for i,t in enumerate((0,1000,2000),1):
        img=Image.new("RGB",(width,height),(0,0,0))
        if (i==2 and mode!="frozen") or (i==3 and mode in ("jump","seam_only")):
            if mode!="seam_only" or i==3:
                ImageDraw.Draw(img).rectangle((20,20,180,180),fill=(255,255,255))
        filename=f"view-{i}.png"
        target=folder/filename
        img.save(target)
        rows.append({"time_ms":t,"file":filename,"sha256":hashlib.sha256(target.read_bytes()).hexdigest()})
    (folder/"capture.json").write_text(json.dumps({"schema":1,"clock":"playwright_virtual_time",
        "webgl_available":True,"functional_animation_verified":False,"captures":rows}))


def test_browser_loop_and_motion_metrics(tmp_path,monkeypatch):
    from modern_harness import iteration_checks as checks
    (tmp_path/"index.html").write_text("<html></html>")
    recipe=BrowserRecipe(id="timeline",kind="browser",methods=("visual","functional"),inputs=("index.html",),
        times_ms=(0,1000,2000),width=320,height=240,require_webgl=True,max_loop_mae=.01,
        min_motion_fraction=.1,timeout_seconds=120)
    item=resolve(CheckPolicy(recipes=(recipe,)),{"chromium":sys.executable},goal_workflow=True,browser_check=True).checks[0]
    mode="loop"
    def execute(argv,cwd,timeout,**kwargs):
        assert argv[3]=="modern_harness.html_capture" and "--deterministic" in argv
        assert "--no-sandbox" not in argv
        fixture_frames(Path(argv[5]),mode)
        return {"exit_code":0,"termination":None,"output_sha256":"a"*64}
    monkeypatch.setattr(checks,"execute",execute)
    result=run_check(item,tmp_path)
    assert result.outcome=="passed" and result.loop_mae==0 and result.motion_fraction>.1
    mode="frozen"
    assert run_check(item,tmp_path).reason=="motion_missing"
    mode="jump"
    assert run_check(item,tmp_path).reason=="loop_difference"
    mode="seam_only"
    folder=tmp_path/"images";folder.mkdir()
    fixture_frames(folder,mode)
    assert image_metrics(folder,(0,1000,2000),320,240)["motion_fraction"]==0
    (folder/"view-1.png").write_bytes(b"tampered")
    with pytest.raises(ValueError):
        image_metrics(folder,(0,1000,2000),320,240)
    with pytest.raises(ValueError):
        resolve(CheckPolicy(recipes=(recipe,)),{"chromium":sys.executable},goal_workflow=True,browser_check=False)


def prepare(store):
    state=store.apply(Change(revision=0,action="owner_set",objective="Create and validate a local artifact"),owner=True)
    def mutate(action,**payload):
        nonlocal state
        state=store.apply(Change(revision=state.revision,action=action,**payload))
    mutate("reserve_model")
    mutate("proposal",proposal={"applicable":True,"vision":"Working artifact",
        "criteria":[{"id":"C1","requirement":"Pass the enrolled test","acceptance":"Actual test invocation","method":"functional"}],
        "milestones":[{"id":"M1","deliverable":"Validated artifact","criteria":["C1"],"check":"Run the enrolled check"}]})
    mutate("reserve_model")
    mutate("critique",critique={"accepted":True})
    return state


def test_check_reservation_scope_freshness_and_no_owner_acceptance(tmp_path):
    store=GoalStore(tmp_path/"goal.db")
    state=prepare(store)
    descriptors=resolved(tmp_path).descriptors
    session=uuid4()
    def change(action,**kwargs):
        return store.apply(Change(revision=store.read().revision,action=action,**kwargs),descriptors=descriptors,session=session)
    attempted=Attempt(milestone="M1",outcome="reported",observation="done",next_action="review")
    with pytest.raises(GoalConflict,match="fresh"):
        change("progress",attempt=attempted)
    state=change("check_start",check_milestone="M1")
    run=state.check_runs[-1]
    with pytest.raises(GoalConflict,match="already active"):
        change("check_start",check_milestone="M1")
    value=CheckResult(id="test",digest=descriptors[0].digest,kind="command",outcome="passed",reason="completed",
                      duration_ms=2,exit_code=0,snapshot="a"*64,execution_digest="b"*64)
    finish={"run_id":run.id,"results":[value]}
    with pytest.raises(GoalConflict):
        store.apply(Change(revision=state.revision,action="check_finish",check_finish=finish),
                    descriptors=descriptors,session=uuid4())
    with pytest.raises(ValueError):
        change("check_finish",check_finish={"run_id":run.id,"results":[value.model_copy(update={"digest":"c"*64})]})
    state=change("check_finish",check_finish=finish)
    assert state.check_runs[-1].passed
    new=change("check_start",check_milestone="M1")
    with pytest.raises(GoalConflict):
        change("progress",attempt=attempted.model_copy(update={"check_run":run.id}))
    run=new.check_runs[-1]
    state=change("check_finish",check_finish={"run_id":run.id,"results":[value]})
    state=change("progress",attempt=attempted.model_copy(update={"check_run":run.id}))
    assert state.status()=="awaiting_validation" and not state.evidence and not state.reviews


def test_mcp_check_failure_drives_real_corrective_attempt(tmp_path):
    root=tmp_path/"artifact";root.mkdir()
    write_command(root,"import pathlib,sys\nsys.exit(0 if pathlib.Path('artifact.txt').read_text()=='ready' else 1)","bad")
    store=GoalStore(tmp_path/"goal.db")
    prepare(store)
    policy=resolved(root);session=uuid4()
    class Worker:
        def selected(self):
            return SimpleNamespace(cwd=root)
        def read(self,method,path,**kwargs):
            assert path=="/internal/projects/goal"
            value=store.read() if method=="GET" else store.apply(kwargs["json"],descriptors=policy.descriptors,session=session)
            return {"goal":value.view()}
    async def scenario():
        mcp=build_mcp(Worker(),goal_workflow=True,goal_checks=policy)
        assert "goal_checks_status" in {t.name for t in await mcp.list_tools()}
        def args():
            return {"revision":store.read().revision,"milestone":"M1","outcome":"reported","observation":"worked","next_action":"review"}
        await mcp.call_tool("goal_progress",args())
        state=store.read()
        assert state.next_milestone()=="M1"
        assert state.attempts[-1].outcome=="needs_revision" and state.check_runs[-1].results[0].reason=="exit_nonzero"
        (root/"artifact.txt").write_text("ready")
        await mcp.call_tool("goal_progress",args())
        state=store.read()
        assert state.status()=="awaiting_validation" and state.check_count==2
        assert state.attempts[-1].check_run==state.check_runs[-1].id
        assert not state.evidence
    asyncio.run(scenario())


def test_final_milestone_runs_all_checks_and_revalidates_earlier_inputs(tmp_path):
    from modern_harness.iteration_checks import run_reserved
    write_command(tmp_path,"pass")
    (tmp_path/"mutator.py").write_text("from pathlib import Path\nPath('artifact.txt').write_text('changed')")
    first=command_policy(tmp_path).recipes[0]
    second=CommandRecipe(id="later",kind="command",phase="final",methods=("inspection",),
        inputs=("mutator.py",),tool="python3",args=("mutator.py",),timeout_seconds=10)
    policy=resolve(CheckPolicy(recipes=(first,second)),{"python3":sys.executable},goal_workflow=True,browser_check=True)
    state=prepare(GoalStore(tmp_path/"goal.db"))
    assert state.relevant_checks(policy.descriptors,"M1")==policy.descriptors
    results=run_reserved(policy,policy.descriptors,tmp_path)
    assert results[0].reason=="input_changed" and results[0].outcome=="incomplete"
    assert results[1].outcome=="passed"


def test_new_session_recovers_abandoned_check_and_bounds_budget(tmp_path):
    from modern_harness.check_contracts import MAX_CHECK_RUNS
    store=GoalStore(tmp_path/"goal.db")
    prepare(store)
    descriptors=resolved(tmp_path).descriptors
    session=uuid4()
    for _ in range(MAX_CHECK_RUNS):
        state=store.apply(Change(revision=store.read().revision,action="check_start",check_milestone="M1"),
                          descriptors=descriptors,session=session)
        session=uuid4()  # simulate explicit revoked/replaced writer
    assert state.check_count==MAX_CHECK_RUNS
    assert len(state.check_runs)<=8 and all(x.status=="interrupted" for x in state.check_runs[:-1])
    with pytest.raises(GoalConflict,match="budget"):
        store.apply(Change(revision=state.revision,action="check_start",check_milestone="M1"),
                    descriptors=descriptors,session=session)
