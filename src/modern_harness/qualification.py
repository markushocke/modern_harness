"""Owner diagnostics using existing project grants, not an agent/benchmark mode."""
import re
import subprocess
from pathlib import Path
from .project_tools import TOOL_NAMES, PACKAGE_SOURCES

# Public, static small artifacts. No source distributions, installation or execution.
PACKAGE_PROBES = {
    "npm": {"source":"npm","name":"is-number","version":"7.0.0"},
    "pypi": {"source":"pypi","name":"idna","version":"3.10","filename":"idna-3.10-py3-none-any.whl"},
}

def probe_executables(opencode, aliases, toolchain):
    if not set(aliases) <= TOOL_NAMES or not Path(opencode).is_absolute():
        raise ValueError("Invalid owner tool qualification")
    rows=[]
    for name, path in [("opencode",Path(opencode)), *((name,toolchain/name) for name in aliases)]:
        row={"tool":name,"status":"failed"}
        # Some target CLIs use different flags; always invoke only known fixed arguments.
        flag={"java":"-version","javac":"-version","go":"version","ffmpeg":"-version","ffprobe":"-version","unzip":"-v"}.get(name,"--version")
        try:
            run=subprocess.run([str(path),flag],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                               timeout=15,check=False)
            row["status"]="passed" if run.returncode==0 else "failed"
            row["exit_code"]=run.returncode
        except (OSError,subprocess.TimeoutExpired):
            row["reason"]="execution_unavailable"
        rows.append(row)
    return rows

async def probe_packages(session,sources):
    if not set(sources) <= PACKAGE_SOURCES:
        raise ValueError("Invalid package source qualification")
    rows=[]
    for source in sorted(set(sources)):
        args=PACKAGE_PROBES[source]
        row={"source":source,"status":"failed"}
        try:
            result=await session.call_tool("fetch_public_package",args)
            value=result.structuredContent
            if (not result.isError and isinstance(value,dict) and
                all(value.get(k)==v for k,v in args.items()) and
                isinstance(value.get("sha256"),str) and re.fullmatch(r"[a-f0-9]{64}",value["sha256"]) and
                type(value.get("size")) is int and value["size"]>0):
                row.update(status="passed",sha256=value["sha256"],size=value["size"])
            else:
                row["reason"]="no_verified_artifact"
        except (ValueError,TypeError,OSError,TimeoutError):
            row["reason"]="broker_unavailable"
        rows.append(row)
    return rows

def summarize(store,session,code,sources,*,vision=False):
    rows,lost=store.snapshot(session=session)
    def observed(producer,stage=None,component=None):
        return any(r["producer"]==producer and (stage is None or r["stage"]==stage)
                   and (component is None or r["component"]==component)
                   and r["outcome"]=="completed" for r in rows)
    def linked(parent_stage,child_producer,child_stage=None):
        parents=[r for r in rows if r["producer"]=="sandbox_mcp" and r["stage"]==parent_stage and
                 r["span_id"] and r["outcome"]=="completed"]
        return any(r["producer"]==child_producer and (child_stage is None or r["stage"]==child_stage) and
                   r["outcome"]=="completed" and any(r["trace_id"]==p["trace_id"] and
                   r["parent_span_id"]==p["span_id"] for p in parents) for r in rows)
    checks={
        "nono":observed("worker","sandbox_lifetime","nono"),
        "knowledge_api":observed("knowledge"),
        "mcp_inventory":observed("sandbox_mcp","list_repositories"),
        "mcp_statistics":observed("sandbox_mcp","statistics"),
        "mcp_knowledge_correlation":linked("statistics","knowledge"),
    }
    for source in sources:
        checks["broker_"+source]=linked("fetch_public_package","worker","package_"+source)
        checks["mcp_package"]=observed("sandbox_mcp","fetch_public_package")
    if vision:
        checks["browser_capture"]=sum(r["producer"]=="sandbox_internal" and r["component"]=="browser"
            and r["stage"]=="vision_capture" and r["outcome"]=="completed" for r in rows)==2
        checks["vision_grounding"]=observed("sandbox_internal","vision_grounding","browser")
    gaps=[r["stage"] for r in rows if r["component"]=="observability" and
          r["outcome"] in ("unavailable","incomplete")]
    nono_seen=any(r["producer"]=="nono_audit_observed" for r in rows)
    return {"qualification_session":str(session),"status":"passed" if code==0 and all(checks.values()) and not lost and not gaps and nono_seen else "incomplete",
            "worker_exit_code":code,"observed_telemetry":checks,"events":len(rows),"telemetry_gaps":sorted(set(gaps)),
            "nono_audit_observed":nono_seen,
            "known_lost_generation_events":lost,"opencode_hook":"not exercised",
            "browser":("randomized local capture observed" if checks.get("browser_capture") else "capture incomplete") if vision else "separate actual browser-check required",
            "vision":("image grounding observed; semantic quality not verified" if checks.get("vision_grounding") else "image grounding incomplete") if vision else "separate actual image probe and semantic review required",
            "coding_inference":"not exercised","note":"No agent conversation, learning, package execution or blanket permission grant."}
