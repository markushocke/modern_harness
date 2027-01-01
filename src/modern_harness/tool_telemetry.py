"""Metadata-only observation of sandbox operations.

The journal is written in the agent's existing writable area. It is
*untrusted observation*, never an authorization, audit or verification grant.
The host owns the export database and consumes only a strict wire schema.
"""
from collections.abc import Callable
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock
from uuid import UUID, uuid4
import hashlib
import json
import os
import re
import stat
import time

from pydantic import BaseModel, ConfigDict, Field
from typing import Literal
from .project_events import Event

JOURNAL_ENV = "HARNESS_TOOL_EVENTS"
MAX_LINE = 1024
MAX_JOURNAL = 16 * 1024 * 1024
WRITER_LIMIT = MAX_JOURNAL - MAX_LINE
MAX_STREAMS = 256
# Exact names only. Unknown custom tools have an opaque, stable hash.
NATIVE = frozenset("bash read write edit apply_patch glob grep list webfetch websearch codesearch task skill question todowrite todoread lsp batch multiedit execute code_mode codemode plan_enter plan_exit".split())
KNOWLEDGE = frozenset("index_repository search find_symbol search_notes save_note list_sources inspect_source statistics list_repositories search_workspace index_workspace index_status context_for_task prepare_task checkpoint_task list_public_research_topics request_public_topic approved_lessons search_public_research research_public_web visual_review_status review_visual_result fetch_public_package goal_status goal_progress goal_checks_status".split())
GRAPH = frozenset("graph_status find_symbols symbol_locations symbol_relationships".split())
MEMORY = frozenset(("recall","get","status"))
NAVIGATION = frozenset(("get_symbols_overview","find_symbol","find_referencing_symbols"))
MCP_TOOLS = {"mcp_knowledge":KNOWLEDGE, "mcp_graph":GRAPH, "mcp_funes":MEMORY, "mcp_serena":NAVIGATION}
SERVER_NAMES = {"harness_knowledge":"mcp_knowledge", "code_dependency_graph":"mcp_graph",
                "session_memory":"mcp_funes", "code_semantic_navigation":"mcp_serena"}
INTERNAL = {"indexer":frozenset(("reconcile","refresh","sync")),
            "funes":frozenset(("invoke","version","index","query","get","status","execute")),
            "browser":frozenset(("capture","review","timeline","launch","navigate","snapshot","webgl_probe","close","vision_capture","vision_grounding")),
            "verification":frozenset(("execute","check")),
            "graph_build":frozenset(("execute",))}
OPENCODE_TOOLS = dict.fromkeys(NATIVE, "opencode_tool")
for server, component in SERVER_NAMES.items():
    for tool in MCP_TOOLS[component]:
        for name in (server+"_"+tool, server+"."+tool, server+"__"+tool, "mcp__"+server+"__"+tool):
            OPENCODE_TOOLS[name] = component
KNOWN_STAGES = NATIVE | frozenset(OPENCODE_TOOLS) | frozenset().union(*MCP_TOOLS.values(), *INTERNAL.values()) | {"hook_registration","model_hook_registration","model_request","journal_capacity","hook_cleanup"}
Component = Literal["opencode_tool","mcp_knowledge","mcp_graph","mcp_funes","mcp_serena","indexer","funes","browser","verification","graph_build","observability"]
Producer = Literal["opencode_hook","sandbox_mcp","sandbox_internal"]
Outcome = Literal["observed","started","completed","failed","interrupted","timeout","unavailable","incomplete","unmatched","ready"]

def safe_stage(name):
    if isinstance(name,str) and name in KNOWN_STAGES:
        return name
    # Avoid arbitrary tool names carrying paths/credentials in the export.
    value = name if isinstance(name,str) and len(name)<=4096 else "invalid"
    return "unknown_" + hashlib.sha256(value.encode("utf-8",errors="replace")).hexdigest()[:16]


class Observation(BaseModel):
    model_config = ConfigDict(extra="forbid",frozen=True)
    producer: Producer
    component: Component
    stage: str = Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}$")
    outcome: Outcome
    stream_id: UUID
    sequence: int = Field(ge=1,le=10**9,strict=True)
    trace_id: UUID
    span_id: UUID
    parent_span_id: UUID | None = None
    agent_conversation_id: UUID | None = None
    agent_message_id: UUID | None = None
    tool_call_id: UUID | None = None
    timestamp_ms: int = Field(ge=0,le=4102444800000,strict=True)
    duration_ms: int | None = Field(default=None,ge=0,le=7*24*3600*1000,strict=True)

    def event(self, session, *, now=None):
        # The host independently classifies the stage, scopes session and checks
        # timestamp bounds. Never trust a producer-supplied project/session ID.
        if self.stage not in KNOWN_STAGES and not re.fullmatch(r"unknown_[a-f0-9]{16}",self.stage):
            raise ValueError("Unrecognized tool stage")
        if self.producer=="opencode_hook":
            if self.component not in ("opencode_tool","observability",*MCP_TOOLS):
                raise ValueError("Invalid OpenCode component")
        elif self.producer=="sandbox_mcp":
            if self.component not in MCP_TOOLS:
                raise ValueError("Invalid MCP component")
        elif self.component not in INTERNAL:
            raise ValueError("Invalid internal component")
        now = time.time() if now is None else now
        # Accept a stale record for explicitly recovered sessions but not
        # nonsensical future timestamps. Reject rather than exposing content.
        if self.timestamp_ms > (now+300)*1000:
            raise ValueError("Invalid future event timestamp")
        return Event(producer=self.producer,component=self.component,stage=self.stage,
                     outcome=self.outcome,stream_id=self.stream_id,sequence=self.sequence,
                     session_id=session,trace_id=self.trace_id,span_id=self.span_id,
                     parent_span_id=self.parent_span_id,agent_conversation_id=self.agent_conversation_id,
                     agent_message_id=self.agent_message_id,tool_call_id=self.tool_call_id,
                     timestamp=datetime.fromtimestamp(self.timestamp_ms/1000,timezone.utc),timestamp_basis="source",
                     duration_ms=self.duration_ms)


# Scope is process-local and never affects permissions.
active_span = ContextVar("harness_tool_span",default=None)
def trace_headers():
    active = active_span.get()
    return ({"X-Harness-Trace":str(active[0]),"X-Harness-Parent-Span":str(active[1])} if active else {})


class Writer:
    def __init__(self):
        self.lock=Lock()
        self.stream=uuid4()
        self.seq=0
        self.pid=os.getpid()

    def append(self, *, producer,component,stage,outcome,trace,span,parent=None,duration=None):
        path=os.getenv(JOURNAL_ENV)
        if not path:
            return
        try:
            with self.lock:
                if self.pid!=os.getpid():
                    self.pid=os.getpid()
                    self.stream=uuid4()
                    self.seq=0
                self.seq+=1
                item=Observation(producer=producer,component=component,stage=safe_stage(stage),
                    outcome=outcome,stream_id=self.stream,sequence=self.seq,trace_id=trace,
                    span_id=span,parent_span_id=parent,duration_ms=duration,
                    timestamp_ms=int(time.time()*1000))
                row=(item.model_dump_json(exclude_none=True)+"\n").encode()
                if len(row)>MAX_LINE:
                    return
                fd=os.open(path,os.O_WRONLY|os.O_APPEND|os.O_NOFOLLOW|os.O_NONBLOCK|os.O_CLOEXEC)
                try:
                    info=os.fstat(fd)
                    if stat.S_ISREG(info.st_mode) and info.st_size+len(row)<=WRITER_LIMIT:
                        os.write(fd,row) # one bounded append, no shared file offset
                finally:
                    os.close(fd)
        except (OSError,ValueError,TypeError):
            # Tool success must not depend on diagnostic I/O.
            pass

writer=Writer()

@contextmanager
def observe(component,stage,*,producer="sandbox_internal",trace_id=None,parent_span_id=None):
    if not os.getenv(JOURNAL_ENV):
        yield {}
        return
    old=active_span.get()
    trace=old[0] if old else (trace_id or uuid4())
    span=uuid4()
    parent=old[1] if old else parent_span_id
    ctx=active_span.set((trace,span))
    started=time.monotonic()
    result={"outcome":"completed"}
    def emit(outcome,duration=None):
        writer.append(producer=producer,component=component,stage=stage,
                      outcome=outcome,trace=trace,span=span,parent=parent,duration=duration)
    emit("started")
    try:
        yield result
    except BaseException as exc:
        import asyncio
        result["outcome"]="interrupted" if isinstance(exc,(asyncio.CancelledError,KeyboardInterrupt)) else "failed"
        raise
    finally:
        try:
            emit(result["outcome"],min(7*24*3600*1000,int((time.monotonic()-started)*1000)))
        finally:
            active_span.reset(ctx)


def record_protocol_result(result, span):
    # MCP errors may be protocol-level results instead of raised exceptions.
    if getattr(result,"isError",False) or (isinstance(result,dict) and result.get("isError") is True):
        span["outcome"]="failed"


def observed_mcp(component, *args, **kwargs):
    """Observe the actual FastMCP handler (including argument validation)."""
    from mcp.server.fastmcp import FastMCP
    class ObservedMCP(FastMCP):
        async def call_tool(self,name,arguments):
            with observe(component,name,producer="sandbox_mcp") as span:
                result=await super().call_tool(name,arguments)
                record_protocol_result(result,span)
                return result
    return ObservedMCP(*args,**kwargs)


def install_open_code_plugin(config_dir, generated):
    """Owner-generated V2 local plugin; no npm dependency or network install."""
    if not os.getenv(JOURNAL_ENV):
        return
    plugin=Path(config_dir)/"harness-tool-observer"
    plugin.mkdir(mode=0o700)
    template=Path(__file__).with_name("opencode_tool_observer.ts").read_text()
    # Serialize only a fixed known-tool catalogue, never project or agent data.
    (plugin/"index.ts").write_text(template.replace("/*__TOOL_CATALOGUE__*/{}",json.dumps(OPENCODE_TOOLS,sort_keys=True)))
    (plugin/"index.ts").chmod(0o600)
    generated.setdefault("plugins",[]).append({"package":str(plugin)})
