"""Contract, real stdio client, Node V2 hook adapter and bounded journal tests.

No installed OpenCode/nono binary is required; that deployment qualification
remains separate from these deterministic protocol tests.
"""
import asyncio
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from uuid import uuid4

import httpx
import pytest

from modern_harness.project_events import EventStore
from modern_harness.project_namespace import ProjectGeneration
from modern_harness.tool_collector import ToolCollector,collect_tools,recover_tools
from modern_harness.tool_telemetry import Observation,install_open_code_plugin,observe,trace_headers


def make_scope(tmp_path):
    scope=ProjectGeneration(project_id=uuid4(),generation=1)
    runtime=tmp_path/"runtime"
    (runtime/"agent").mkdir(parents=True,mode=0o700)
    return EventStore(runtime/"events.db",scope),uuid4(),runtime


def test_nested_local_tool_trace_and_http_headers(tmp_path):
    from modern_harness.knowledge_client import client
    store,session,runtime=make_scope(tmp_path)
    seen={}
    def endpoint(request):
        seen.update(request.headers)
        return httpx.Response(200,json={})
    with collect_tools(store,session,runtime):
        with observe("mcp_knowledge","index_repository",producer="sandbox_mcp"):
            parent=trace_headers()
            with observe("indexer","sync"):
                with client("http://fixture.example","mh-project-"+"x"*43,
                            transport=httpx.MockTransport(endpoint)) as http:
                    http.get("/knowledge/info")
                assert seen["x-harness-trace"]==parent["X-Harness-Trace"]
                assert seen["x-harness-parent-span"]!=parent["X-Harness-Parent-Span"]
            assert trace_headers()==parent
        assert trace_headers()=={}
        with pytest.raises(RuntimeError):
            with observe("mcp_funes","recall",producer="sandbox_mcp"):
                raise RuntimeError("PRIVATE_SOURCE")
    rows,_=store.snapshot()
    mcp=[r for r in rows if r["producer"]=="sandbox_mcp"]
    sync=[r for r in rows if r["component"]=="indexer"]
    assert [r["outcome"] for r in sync]==["started","completed"]
    assert sync[0]["trace_id"]==mcp[0]["trace_id"]
    assert sync[0]["parent_span_id"]==mcp[0]["span_id"]
    assert sync[0]["span_id"]==seen["x-harness-parent-span"]
    assert [r["outcome"] for r in mcp[-2:]]==["started","failed"]
    assert "PRIVATE_SOURCE" not in repr(rows)
    trace=sync[0]["trace_id"]
    assert len(store.snapshot(trace=trace)[0])==4
    assert len(store.snapshot(stage="sync",producer="sandbox_internal")[0])==2
    assert store.snapshot(errors=True)[0]


def test_real_mcp_stdio_instrumentation(tmp_path):
    from mcp import ClientSession,StdioServerParameters
    from mcp.client.stdio import stdio_client
    store,session,runtime=make_scope(tmp_path)
    script=tmp_path/"server.py"
    script.write_text("""
from modern_harness.tool_telemetry import observed_mcp,trace_headers
mcp=observed_mcp("mcp_knowledge","fixture")
@mcp.tool()
def search(query:str)->dict:
    return {"trace":trace_headers()["X-Harness-Trace"],"input":query}
@mcp.tool()
def index_repository(force:bool=False)->dict:
    raise RuntimeError("PRIVATE_EXCEPTION")
mcp.run(transport="stdio")
""")
    async def run():
        params=StdioServerParameters(command=sys.executable,args=[str(script)],
                                     env=dict(os.environ))
        async with stdio_client(params) as (read,write):
            async with ClientSession(read,write) as mcp:
                await mcp.initialize()
                good=await mcp.call_tool("search",{"query":"PRIVATE_ARGUMENT"})
                assert not good.isError
                bad=await mcp.call_tool("index_repository",{"force":True})
                assert bad.isError
                wrong=await mcp.call_tool("search",{})
                assert wrong.isError
    with collect_tools(store,session,runtime):
        asyncio.run(run())
    rows,_=store.snapshot(producer="sandbox_mcp")
    assert [(r["stage"],r["outcome"]) for r in rows]==[
        ("search","started"),("search","completed"),
        ("index_repository","started"),("index_repository","failed"),
        ("search","started"),("search","failed")]
    assert "PRIVATE_ARGUMENT" not in repr(rows) and "PRIVATE_EXCEPTION" not in repr(rows)


@pytest.mark.skipif(shutil.which("node") is None,reason="Node is needed to exercise the generated V2 hook adapter")
def test_opencode_v2_hook_adapter(tmp_path):
    store,session,runtime=make_scope(tmp_path)
    with collect_tools(store,session,runtime):
        config_dir=tmp_path/"generated"
        config_dir.mkdir()
        generated={}
        install_open_code_plugin(config_dir,generated)
        plugin=Path(generated["plugins"][0]["package"])/"index.ts"
        # Run the actual generated pure JS hook logic with Node. The .mjs copy
        # makes this test work on Node versions without native TS loading.
        module=plugin.with_suffix(".mjs")
        module.write_bytes(plugin.read_bytes())
        js=tmp_path/"exercise.mjs"
        js.write_text("""
import plugin from %s;
const callbacks={};
const register=async (name,fn)=>{callbacks[name]=fn;};
const cleanup=await plugin.setup({tool:{hook:register},session:{hook:register}});
const a={sessionID:"PRIVATE_SESSION",messageID:"PRIVATE_MESSAGE",id:"call_a",tool:"bash",input:{command:"PRIVATE_COMMAND"}};
const b={...a,id:"call_b",tool:"harness_knowledge_search",input:{query:"PRIVATE_QUERY"}};
const c={...a,id:"call_c",tool:"PRIVATE_CUSTOM_TOOL"};
const model={sessionID:a.sessionID,messageID:a.messageID,model:{providerID:"harness"},headers:{}};
callbacks["model.request"](model);
if (!model.headers["X-Harness-Agent-Conversation"] || !model.headers["X-Harness-Trace"]) throw Error("model hook did not correlate");
callbacks["execute.before"](a);
callbacks["execute.before"](b);
callbacks["execute.after"]({...b,status:"error",error:{message:"PRIVATE_FAILURE"}});
callbacks["execute.after"]({...a,status:"completed",result:{content:"PRIVATE_RESULT"}});
callbacks["execute.before"](c);
cleanup();
""" % json.dumps(module.as_uri()))
        subprocess.run(["node",str(js)],check=True,capture_output=True,timeout=10)
    rows,_=store.snapshot(producer="opencode_hook")
    assert [(r["stage"],r["outcome"]) for r in rows[:7]]==[
        ("hook_registration","ready"),("model_hook_registration","ready"),("model_request","observed"),
        ("bash","started"),("harness_knowledge_search","started"),("harness_knowledge_search","failed"),("bash","completed")]
    bash=[r for r in rows if r["stage"]=="bash"]
    assert bash[0]["span_id"]==bash[1]["span_id"] and bash[0]["tool_call_id"]==bash[1]["tool_call_id"]
    assert rows[4]["component"]=="mcp_knowledge"
    model=rows[2]
    assert model["agent_conversation_id"]==bash[0]["agent_conversation_id"]
    assert model["agent_message_id"]==bash[0]["agent_message_id"]
    from modern_harness.project_events import Event
    store.add(Event(session_id=session,producer="gateway",component="inference",stage="request",outcome="started",
                    trace_id=model["trace_id"]))
    assert any(r["producer"]=="gateway" for r in store.snapshot(conversation=model["agent_conversation_id"])[0])
    summary=store.telemetry_summary(producer="opencode_hook",stage="bash")
    assert summary["groups"][0]["outcomes"]=={"started":1,"completed":1}
    assert summary["groups"][0]["duration_samples"]==1
    unknown=[r for r in rows if r["stage"].startswith("unknown_")]
    assert [r["outcome"] for r in unknown]==["started","interrupted"]
    assert "PRIVATE_" not in repr(rows)
    assert not store.snapshot(stage="opencode_hook_coverage")[0]


def test_journal_validation_recovery_and_gap(tmp_path):
    store,session,runtime=make_scope(tmp_path)
    trace,span,stream=uuid4(),uuid4(),uuid4()
    with collect_tools(store,session,runtime):
        path=Path(os.environ["HARNESS_TOOL_EVENTS"])
        def wire(seq,stage="search",outcome="started"):
            return Observation(producer="sandbox_mcp",component="mcp_knowledge",stage=stage,outcome=outcome,
                stream_id=stream,sequence=seq,trace_id=trace,span_id=span,
                timestamp_ms=int(time.time()*1000)).model_dump_json()
        with path.open("a") as out:
            out.write(wire(2)+"\n") # missing first record
            out.write(wire(3,"private_credential") +"\n")
            out.write('{"project_id":"PRIVATE_OTHER_PROJECT","stage":"injected"}\n')
            out.write('partial')
    rows,lost=store.snapshot()
    assert lost>=3
    assert any(r["stage"]=="tool_journal_partial" for r in rows)
    assert any(r["stage"]=="tool_journal_invalid" for r in rows)
    assert any(r["stage"]=="tool_journal_sequence_gap" for r in rows)
    assert any(r["outcome"]=="interrupted" and r["span_id"]==str(span) for r in rows)
    assert "PRIVATE_OTHER_PROJECT" not in repr(rows) and "private_credential" not in repr(rows)
    recover_tools(store,session,runtime)
    replayed,lost2=store.snapshot()
    assert sum(r["producer"]=="sandbox_mcp" for r in replayed)==1
    assert sum(r["outcome"]=="interrupted" and r["span_id"]==str(span) for r in replayed)==1
    assert lost2==lost


@pytest.mark.parametrize("audit_path", [
    "agent/state/nono/audit",
    "agent/home/.nono/audit",
    "agent/state/nono/audit/sessions",
    "agent/home/.nono/audit/sessions",
])
def test_project_local_nono_audit_metadata_only(tmp_path,audit_path):
    store,session,runtime=make_scope(tmp_path)
    root=runtime/audit_path
    root.mkdir(parents=True)
    old=root/"previous"
    old.mkdir()
    (old/"audit-events.ndjson").write_text(json.dumps({"sequence":0,"event":{"type":"session_started","command":["PRIVATE_OLD"]}})+"\n")
    with collect_tools(store,session,runtime):
        # nono also creates root-level ledger files, not session directories.
        ledger_root=root.parent if root.name=="sessions" else root
        (ledger_root/"ledger.ndjson").write_text(json.dumps({"session_id":"PRIVATE_LEDGER"})+"\n")
        (ledger_root/"ledger.lock").touch()
        current=root/"session-current";current.mkdir()
        rows=[
            {"type":"session_started","started":"2026-01-01T00:00:00Z","command":["PRIVATE_COMMAND"]},
            {"type":"network","event":{"timestamp_unix_ms":int(time.time()*1000),"decision":"deny","host":"PRIVATE_HOST"}},
            {"type":"capability_decision","entry":{"decision":{"Denied":{"reason":"PRIVATE_REASON"}},"request":{"path":"PRIVATE_PATH"},"duration_ms":15}},
            {"type":"command_policy","event":{"decision":"exec","command":"git","argv_display":["PRIVATE_ARGS"]}},
            {"type":"sandbox_runtime","event":{"tool_sandbox_active":False}},
            {"type":"session_ended","ended":"2026-01-01T00:01:00Z","exit_code":0}]
        (current/"audit-events.ndjson").write_text("".join(json.dumps({"sequence":i,"event":row})+"\n" for i,row in enumerate(rows)))
    audit,_=store.snapshot(producer="nono_audit_observed")
    assert [(r["stage"],r["outcome"]) for r in audit]==[
        ("audit_session_started","started"),("audit_network","denied"),
        ("audit_capability_decision","denied"),("audit_command_policy","allowed"),
        ("audit_sandbox_runtime","unmediated"),("audit_session_ended","completed")]
    assert audit[3]["operation"]=="git"
    assert all(r["session_id"]==str(session) for r in audit)
    assert "PRIVATE_" not in repr(audit)
    assert audit[1]["timestamp_basis"]=="source" and audit[2]["timestamp_basis"]=="ingested"
    assert not [r for r in store.snapshot(component="observability")[0]
                if r["stage"].startswith("nono_audit_")]


def test_nono_audit_direct_root_does_not_follow_session_symlinks(tmp_path):
    store,session,runtime=make_scope(tmp_path)
    root=runtime/"agent/state/nono/audit"
    root.mkdir(parents=True)
    foreign=tmp_path/"foreign";foreign.mkdir()
    (foreign/"audit-events.ndjson").write_text(json.dumps({"sequence":0,"event":{"type":"session_ended","exit_code":0}})+"\n")
    with collect_tools(store,session,runtime):
        (root/"foreign-session").symlink_to(foreign,target_is_directory=True)
    assert not store.snapshot(producer="nono_audit_observed")[0]
    assert store.snapshot(stage="nono_audit_unreadable")[0]
    assert store.snapshot(stage="nono_audit_coverage")[0]


def test_tool_journal_rejects_replaced_agent_directory(tmp_path):
    store,session,runtime=make_scope(tmp_path)
    (runtime/"agent").rmdir()
    outside=tmp_path/"foreign";outside.mkdir()
    (runtime/"agent").symlink_to(outside,target_is_directory=True)
    with collect_tools(store,session,runtime):
        assert "HARNESS_TOOL_EVENTS" not in os.environ
    assert not list(outside.iterdir())
    assert store.snapshot(stage="tool_journal_open")[0][0]["outcome"]=="unavailable"
