"""Goal qualification, bounded progression, scope and actual-evidence semantics."""
import asyncio
import importlib
import json
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from pydantic import ValidationError

from modern_harness.goal_workflow import (
    Change, GoalConflict, GoalCritique, GoalProposal, GoalStore, HostEvidence,
    MAX_HISTORY, MAX_MODEL_CALLS,
)
from modern_harness.goal_gateway import (
    GoalClient, DRAFT_NOTICE, CRITIC_NOTICE, goal_blocks, initial_objective, prepare_goal,
)
from modern_harness.gateway_context import Scope, TurnCache, enrich
from modern_harness.goal_evidence import lifecycle_evidence

OBJECTIVE = ("Create an offline animation with plausible articulated geometry and a seamless "
             "loop. Check actual output and preserve a working version throughout the task.")

PROPOSAL = {
    "applicable": True, "vision": "Distinct adult and calf, staged movement with fixed foot targets",
    "criteria": [
        {"id": "C1", "requirement": "Distinct anatomy", "acceptance": "Compare silhouette", "method": "visual"},
        {"id": "C2", "requirement": "Seamless loop", "acceptance": "Compare identical loop endpoints", "method": "functional"},
    ],
    "milestones": [
        {"id":"M1","deliverable":"Articulated animals","criteria":["C1"],"check":"Render side view"},
        {"id":"M2","deliverable":"Motion","criteria":["C2"],"depends_on":["M1"],"check":"Test loop endpoints"},
    ],
    "gaps":[{"criterion":"C1","question":"What are adult and juvenile giraffe limb proportions?","public_research":True}],
}


def mutate(store, action, *, owner=False, **payload):
    state = store.read()
    return store.apply(Change(revision=state.revision if state else 0,action=action,**payload),owner=owner)


def qualified(store):
    mutate(store,"owner_set",owner=True,objective=OBJECTIVE)
    mutate(store,"reserve_model")
    mutate(store,"proposal",proposal=PROPOSAL)
    mutate(store,"reserve_model")
    return mutate(store,"critique",critique={"accepted":True})


def attempt(store, step, outcome="reported"):
    return mutate(store,"progress",attempt={"milestone":step,"outcome":outcome,
        "observation":"Observed result, still advisory","next_action":"Check current artifact"})


def test_order_critique_and_strict_proposal():
    import copy
    for change in (
        lambda p: p["milestones"][0].update(depends_on=["M2"]),
        lambda p: p["milestones"][1].update(criteria=["C9"]),
        lambda p: p["milestones"].pop(),
        lambda p: p["milestones"][0].update(command="execute something"),
    ):
        p=copy.deepcopy(PROPOSAL)
        change(p)
        with pytest.raises(ValidationError):
            GoalProposal.model_validate(p)
    with pytest.raises(ValidationError):
        GoalCritique(accepted=True,issues=["missing requirement"])


def test_state_persistence_order_cas_and_owner_only(tmp_path):
    store=GoalStore(tmp_path/"goal.db")
    first=qualified(store)
    assert first.status()=="in_progress"
    assert first.next_milestone()=="M1"
    with pytest.raises(GoalConflict):
        attempt(store,"M2")
    with pytest.raises(GoalConflict):
        store.apply(Change(revision=1,action="reserve_model"))
    with pytest.raises(PermissionError):
        mutate(store,"evidence",evidence={"kind":"functional","receipt":"a"*64,"outcome":"passed","observation":"fabricated"})
    with pytest.raises(GoalConflict):
        mutate(store,"owner_review",owner=True,review={"criterion":"C1","outcome":"accepted","observation":"premature"})
    attempt(store,"M1")
    done=attempt(store,"M2")
    assert done.status()=="awaiting_validation" and done.next_milestone() is None
    store=GoalStore(store.path)
    assert store.read()==done
    assert attempt(store,"M1","needs_revision").next_milestone()=="M1"
    assert attempt(store,"M1").next_milestone()=="M2"
    assert attempt(store,"M2").status()=="awaiting_validation"
    assert mutate(store,"evidence",owner=True,evidence={"kind":"functional","receipt":"b"*64,"outcome":"passed","observation":"host receipt"}).status()=="awaiting_validation"
    for criterion in ("C1","C2"):
        state=mutate(store,"owner_review",owner=True,review={"criterion":criterion,"outcome":"accepted","observation":"owner inspected artifact"})
    assert state.status()=="owner_accepted"
    assert mutate(store,"owner_review",owner=True,review={"criterion":"C2","outcome":"rejected","observation":"loop seam"}).status()=="correction_required"
    with pytest.raises(GoalConflict):
        attempt(store,"M1","needs_revision")
    assert GoalStore(tmp_path/"other"/"goal.db").read() is None


def test_iteration_and_model_limits_and_history(tmp_path):
    store=GoalStore(tmp_path/"goal.db")
    qualified(store)
    for _ in range(3):
        state=attempt(store,"M1","needs_revision")
    assert state.status()=="iteration_exhausted"
    with pytest.raises(GoalConflict):
        attempt(store,"M1")
    for _ in range(MAX_HISTORY+5):
        state=mutate(store,"owner_set",owner=True,objective=OBJECTIVE)
    assert len(store.history())==MAX_HISTORY
    for _ in range(MAX_MODEL_CALLS):
        state=mutate(store,"reserve_model")
    assert state.status()=="qualification_incomplete"
    with pytest.raises(GoalConflict):
        mutate(store,"reserve_model")
    assert store.read().objective==OBJECTIVE


def test_qualification_targeted_research_once_and_resume(tmp_path):
    store=GoalStore(tmp_path/"goal.db")
    calls=[]; searches=[]; events=[]
    def knowledge(req):
        if req.method=="GET":
            s=store.read()
        else:
            s=store.apply(json.loads(req.content))
        return httpx.Response(200,json={"goal":s.view() if s else None})

    def model(req):
        body=json.loads(req.content)
        calls.append(body)
        value=PROPOSAL if body["messages"][0]["content"]==DRAFT_NOTICE else {"accepted":True}
        return httpx.Response(200,json={"choices":[{"finish_reason":"stop","message":{"content":json.dumps(value)}}],
                                     "usage":{"prompt_tokens":100,"completion_tokens":200}})

    class Discovery:
        async def discover(self,live,scope,query,candidates,turn):
            searches.append(query)
            return [{"kind":"live_public_reference","digest":"a"*64,"text":"Relevant evidence","assessment":None},
                    {"kind":"code_snapshot","digest":"b"*64,"text":"private code"}]

    async def scenario():
        def session():
            return SimpleNamespace(goal_lock=asyncio.Lock(),goal_auto_attempts=0,live=object(),
                scope=Scope(repositories=[str(uuid4())],model="coding",context=65536,output=8192,
                            public_research=True,live_research=True))
        async with httpx.AsyncClient(base_url="http://knowledge.test",transport=httpx.MockTransport(knowledge)) as k, \
                httpx.AsyncClient(base_url="http://model.test",transport=httpx.MockTransport(model)) as m:
            s=session()
            body={"messages":[{"role":"user","content":OBJECTIVE}],"tools":[{"type":"function"}]}
            emit=lambda stage,result,**extra:events.append((stage,result))
            first=await prepare_goal(s,body,m,GoalClient(k),Discovery(),emit=emit)
            assert first.managed and first.state.status()=="in_progress"
            assert first.state.research=="retrieved" and len(first.state.research_notes)==1
            assert len(calls)==2 and len(searches)==1
            assert PROPOSAL["gaps"][0]["question"] in searches[0]
            assert calls[1]["messages"][0]["content"]==CRITIC_NOTICE
            assert "Relevant evidence" in calls[1]["messages"][1]["content"]
            s=session()  # new gateway registration, persisted state
            again=await prepare_goal(s,body,m,GoalClient(k),Discovery(),emit=emit)
            assert again.state==first.state and len(calls)==2 and len(searches)==1
            feedback=SimpleNamespace(status="changes_requested",id=uuid4(),round=1)
            assert "changes_requested" in goal_blocks(again.state,feedback)[0]
            assert OBJECTIVE in goal_blocks(again.state)[-1]
    asyncio.run(scenario())


def test_initial_objective_excludes_short_secrets_and_compaction():
    body={"messages":[{"role":"user","content":OBJECTIVE}],"tools":[{}]}
    assert initial_objective(body)==OBJECTIVE
    assert initial_objective({**body,"tools":[]}) is None
    assert initial_objective({**body,"response_format":{"type":"json_object"}}) is None
    assert initial_objective({"messages":[{"role":"user","content":OBJECTIVE+" password: abc"}],"tools":[{}]}) is None
    assert initial_objective(body,credentials=("seamless",)) is None


def test_injection_keeps_goal_when_retrieval_fails(tmp_path):
    state=qualified(GoalStore(tmp_path/"goal.db"))
    body={"messages":[{"role":"user","content":OBJECTIVE}],"tools":[{}]}
    raw=json.dumps(body).encode()
    scope=Scope(repositories=[str(uuid4())],model="coding",context=65536,output=8192)
    async def run():
        async with httpx.AsyncClient(base_url="http://knowledge.test",transport=httpx.MockTransport(lambda r:httpx.Response(503))) as client:
            result,outcome,refs=await enrich(body,raw,scope,client,TurnCache(),[],goal_blocks=goal_blocks(state))
        assert OBJECTIVE in result.decode()
        assert "Modern Harness project objective" in result.decode()
        assert not refs
    asyncio.run(run())


def test_actual_receipt_not_criterion_acceptance():
    report={"state":"completed","id":"report-id","outcome":{"verification":"passed","test_evidence":[{"snapshot":"a"*64}]},"stages":{
        "verification":{"status":"ok","result":{"verified":True,"inputs_unchanged":True,"reports":[{"verified":True}]}},
        "visual_review":{"status":"failed","result":{"verified":False,"status":"stale_capture"}},
    }}
    functional, visual=lifecycle_evidence(report)
    assert functional.kind=="functional" and functional.outcome=="passed" and functional.snapshot=="a"*64
    assert visual.outcome=="incomplete"
    report["outcome"]["verification"]="changed"
    assert lifecycle_evidence(report)[0].outcome=="incomplete"
    assert not lifecycle_evidence({"state":"running","id":"report-id"})


def test_gateway_real_request_qualification_and_telemetry(tmp_path):
    from fastapi.testclient import TestClient
    from modern_harness.intelligence_gateway import create_app, SESSION_PATH
    from modern_harness.project_namespace import ProjectGrant

    g=ProjectGrant(project_id=uuid4(),generation=1,session_id=uuid4(),
                   repositories=(uuid4(),),goal_workflow=True)
    project_token="mh-project-"+"A"*43
    store=GoalStore(tmp_path/"goal.db")
    forwarded=[]; qualified_calls=[]
    async def knowledge(req):
        assert req.headers["authorization"]=="Bearer "+project_token
        if req.url.path=="/internal/projects/scope":
            return httpx.Response(200,json=g.model_dump(mode="json"))
        if req.url.path=="/internal/projects/goal":
            state=store.read() if req.method=="GET" else store.apply(json.loads(req.content))
            return httpx.Response(200,json={"goal":state.view() if state else None})
        return httpx.Response(200,json={"groups":[{"repository_id":str(g.repositories[0]),"results":[]}]})

    async def model(req):
        body=json.loads(req.content)
        first=body["messages"][0]["content"]
        if first in (DRAFT_NOTICE,CRITIC_NOTICE):
            qualified_calls.append(first)
            value=PROPOSAL if first==DRAFT_NOTICE else {"accepted":True}
            return httpx.Response(200,json={"choices":[{"finish_reason":"stop","message":{"content":json.dumps(value)}}]})
        forwarded.append(body)
        class Wire(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield b'{"choices":[{"message":{"content":"ok"},"finish_reason":"stop"}]}'
        return httpx.Response(200,headers={"content-type":"application/json"},stream=Wire())

    def auth(token):
        return {"Authorization":"Bearer "+token}

    with TestClient(create_app(key="legacy-test-key-not-production",admin_key="independent-admin-key",models="coding",
                              knowledge_transport=httpx.MockTransport(knowledge),
                              upstream_transport=httpx.MockTransport(model))) as client:
        scope={"repositories":[str(g.repositories[0])],"model":"coding","context":65536,"output":8192}
        r=client.post(SESSION_PATH,headers={**auth("independent-admin-key"),"X-Harness-Project-Session":project_token},json=scope)
        assert r.status_code==200 and r.json()["goal_workflow"] is True
        token=r.json()["api_key"]
        body={"model":"coding","messages":[{"role":"user","content":OBJECTIVE}],
              "tools":[{"type":"function","function":{"name":"check","parameters":{"type":"object"}}}]}
        assert client.post("/v1/chat/completions",headers=auth(token),json=body).status_code==200
        assert len(qualified_calls)==2
        assert "Modern Harness project objective" in forwarded[0]["messages"][0]["content"]
        assert store.read().status()=="in_progress"
        events=client.get(SESSION_PATH+"/events",headers=auth(token)).json()["events"]
        assert {e["stage"] for e in events if e["component"]=="goal"} >= {"goal_begin","goal_vision","goal_critique","goal_context"}
        assert OBJECTIVE not in json.dumps(events)
        assert client.post("/v1/chat/completions",headers=auth(token),json=body).status_code==200
        assert len(qualified_calls)==2


def test_invalid_qualification_never_passes_or_reserves_unbounded_calls(tmp_path):
    store=GoalStore(tmp_path/"goal.db")
    mutate(store,"owner_set",owner=True,objective=OBJECTIVE)
    calls=[]
    def knowledge(req):
        state=store.read() if req.method=="GET" else store.apply(json.loads(req.content))
        return httpx.Response(200,json={"goal":state.view()})
    def model(req):
        calls.append(req)
        return httpx.Response(200,json={"choices":[{"finish_reason":"length","message":{"content":json.dumps(PROPOSAL)}}]})

    async def scenario():
        session=SimpleNamespace(goal_lock=asyncio.Lock(),goal_auto_attempts=0,live=object(),
            scope=Scope(repositories=[uuid4()],model="coding",context=65536,output=8192))
        async with httpx.AsyncClient(base_url="http://k.test",transport=httpx.MockTransport(knowledge)) as k, \
                httpx.AsyncClient(base_url="http://m.test",transport=httpx.MockTransport(model)) as m:
            for _ in range(7):
                state=(await prepare_goal(session,{},m,GoalClient(k),None,emit=lambda *a,**k:None)).state
            assert len(calls)==MAX_MODEL_CALLS and state.proposal is None
            assert state.status()=="qualification_incomplete"
    asyncio.run(scenario())


def test_mcp_progress_tools_are_opt_in_and_forwards_revision(tmp_path):
    from modern_harness.worker_mcp import build_mcp
    store=GoalStore(tmp_path/"goal.db")
    state=qualified(store)
    class Worker:
        def read(self,method,path,**kwargs):
            assert path=="/internal/projects/goal"
            value=store.read() if method=="GET" else store.apply(kwargs["json"])
            return {"goal":value.view()}
    async def run():
        disabled=build_mcp(Worker())
        assert "goal_progress" not in {t.name for t in await disabled.list_tools()}
        enabled=build_mcp(Worker(),goal_workflow=True)
        assert {"goal_status","goal_progress"} <= {t.name for t in await enabled.list_tools()}
        await enabled.call_tool("goal_status",{})
        await enabled.call_tool("goal_progress",{"revision":state.revision,"milestone":"M1","outcome":"reported",
            "observation":"Rendered a side view","next_action":"Run the loop checks"})
        assert store.read().next_milestone()=="M2"
    asyncio.run(run())
