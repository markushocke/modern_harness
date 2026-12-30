// OpenCode V2 server plugin. Pure Node/Bun builtins, no package installation.
// Imported by an owner-generated local plugin configuration; no output data,
// tool inputs, permission resources, raw session identifiers or network calls.
import { createHash, randomUUID } from "node:crypto";
import { constants, openSync, fstatSync, writeSync, closeSync } from "node:fs";
import { performance } from "node:perf_hooks";

const catalogue = /*__TOOL_CATALOGUE__*/{};
const maxBytes = 16 * 1024 * 1024 - 1024;
const maxActive = 2048;
const digest = value => createHash("sha256").update(value).digest("hex");
const bounded = value => typeof value === "string" && value.length > 0 && value.length <= 512;
function opaqueId(salt, ...values) {
  const hex = digest(JSON.stringify([salt, ...values])).slice(0, 32);
  return [hex.slice(0,8),hex.slice(8,12), "5"+hex.slice(13,16),
    "8"+hex.slice(17,20),hex.slice(20)].join("-");
}
const clock = () => performance.now();

export default {
  id: "modern-harness-tool-observer",
  async setup(ctx) {
    const path = process.env.HARNESS_TOOL_EVENTS;
    if (!path) return;
    const salt = path.split("/").pop(); // session-local filename, never exported
    const stream = randomUUID();
    let sequence=0, ready=false, overflow=false;
    const active=new Map();
    function emit(component,stage,outcome,span,extra={}) {
      const row = {producer:"opencode_hook",component,stage,outcome,
        stream_id:stream,sequence:++sequence,trace_id:span.trace_id,span_id:span.span_id,
        timestamp_ms:Date.now(),...extra};
      const data=Buffer.from(JSON.stringify(row)+"\n","utf8");
      if (data.length>1024) return;
      let fd;
      try {
        fd=openSync(path,constants.O_WRONLY|constants.O_APPEND|constants.O_NOFOLLOW|constants.O_NONBLOCK);
        const info=fstatSync(fd);
        if (info.isFile() && info.size+data.length<=maxBytes) writeSync(fd,data);
      } catch {
        // Observability must never block or change a tool's outcome.
      } finally {
        if(fd!==undefined) { try { closeSync(fd); } catch {} }
      }
    }
    function marker(stage,outcome) {
      const id=randomUUID();
      emit("observability",stage,outcome,{trace_id:id,span_id:id});
    }
    function identity(event) {
      // V2 tool hook metadata: sessionID, messageID, id, tool, status.
      // No access to input/result/error.
      if (![event?.sessionID,event?.messageID,event?.id,event?.tool].every(bounded)) return null;
      const call=opaqueId(salt,"call",event.sessionID,event.messageID,event.id);
      const known=Object.prototype.hasOwnProperty.call(catalogue,event.tool);
      return {call,component:known?catalogue[event.tool]:"opencode_tool",
        stage:known?event.tool:"unknown_"+digest(event.tool).slice(0,16),
        agent_conversation_id:opaqueId(salt,"session",event.sessionID),
        agent_message_id:opaqueId(salt,"message",event.sessionID,event.messageID),
        tool_call_id:call};
    }
    function end(entry,outcome) {
      const {component,stage,span,started,metadata}=entry;
      emit(component,stage,outcome,span,{...metadata,
        duration_ms:Math.min(604800000,Math.max(0,Math.floor(clock()-started)))});
    }
    function entry(info) {
      const span_id=randomUUID();
      return {component:info.component,stage:info.stage,span:{trace_id:span_id,span_id},
        started:clock(),metadata:{agent_conversation_id:info.agent_conversation_id,
          agent_message_id:info.agent_message_id,tool_call_id:info.tool_call_id}};
    }
    const before = event => {
      if (!ready) return;
      try {
        const info=identity(event);
        if(!info) { marker("hook_registration","incomplete"); return; }
        if(active.has(info.call)) { end(active.get(info.call),"interrupted"); active.delete(info.call); }
        if(active.size>=maxActive) {
          if(!overflow) { marker("journal_capacity","incomplete"); overflow=true; }
          return;
        }
        const item=entry(info);
        active.set(info.call,item);
        emit(item.component,item.stage,"started",item.span,item.metadata);
      } catch { marker("hook_registration","incomplete"); }
    };
    const after = event => {
      if (!ready) return;
      try {
        const info=identity(event);
        if(!info) { marker("hook_registration","incomplete"); return; }
        let item=active.get(info.call);
        if(!item) {
          // A resumed/missed before-hook is not fabricated as a start.
          marker("hook_registration","unmatched");
          item=entry(info);
          emit(item.component,item.stage,event.status==="completed"?"completed":event.status==="error"?"failed":"incomplete",
            item.span,item.metadata);
          return;
        }
        active.delete(info.call);
        end(item,event.status==="completed"?"completed":event.status==="error"?"failed":"incomplete");
      } catch { marker("hook_registration","incomplete"); }
    };
    try {
      await ctx.tool.hook("execute.before",before);
      await ctx.tool.hook("execute.after",after);
      ready=true;
      marker("hook_registration","ready");
    } catch { marker("hook_registration","unavailable"); }
    // Model correlation uses the V2 provider-scoped header hook. No raw
    // OpenCode session ID or message ID crosses the gateway boundary.
    try {
      await ctx.session.hook("model.request", event => {
        try {
          if (!bounded(event?.sessionID) || !event.headers || (event.model?.providerID && event.model.providerID!=="harness")) return;
          const conversation=opaqueId(salt,"session",event.sessionID);
          const message=bounded(event.messageID)?opaqueId(salt,"message",event.sessionID,event.messageID):null;
          const trace=randomUUID();
          event.headers["X-Harness-Trace"]=trace;
          event.headers["X-Harness-Parent-Span"]=trace;
          event.headers["X-Harness-Agent-Conversation"]=conversation;
          if(message) event.headers["X-Harness-Agent-Message"]=message;
          emit("opencode_tool","model_request","observed",{trace_id:trace,span_id:trace},
            {agent_conversation_id:conversation,...(message?{agent_message_id:message}:{})});
        } catch { marker("model_hook_registration","incomplete"); }
      },{providerID:"harness"});
      marker("model_hook_registration","ready");
    } catch { marker("model_hook_registration","unavailable"); }
    return () => {
      ready=false;
      for(const item of active.values()) end(item,"interrupted");
      active.clear();
      marker("hook_cleanup","completed");
    };
  },
};
