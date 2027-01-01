"""Owner-selected offline timeline qualification using nono AND Chromium sandbox.

No download, network, model calls, verification-by-screenshot or no-sandbox
fallback. The persistent output is a diagnostic artifact, not indexed evidence.
"""
import json
import hashlib
from pathlib import Path
import os
import socket
import subprocess
import tempfile
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field

from .visual_capture import relative_path, read_regular
from .project_runtime import use, prepare, isolation_canary
from .project_events import host_event
from .tool_collector import collect_tools
from .tool_telemetry import observe


class Timeline(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    entry: str
    browser: str
    output: str
    trace_id: UUID | None = None
    parent_span_id: UUID | None = None
    times_ms: list[int] = Field(min_length=1, max_length=16)


def capture_inside(file):
    from .worker_agent import check_ipc
    from .html_capture import render
    check_ipc()
    spec = Timeline.model_validate_json(Path(file).read_text())
    with observe("browser","timeline",trace_id=spec.trace_id,parent_span_id=spec.parent_span_id):
        render(spec.entry, spec.output, spec.browser, spec.times_ms, deterministic=True)


def qualify(registry, project, cfg, config_path, entry, browser, times):
    from .worker_agent import validate_launch, sandbox_command, runtime_env
    from .credentials import FILES, key_path
    from .project_cli import events
    relative_path(entry)
    browser = Path(browser).expanduser().resolve(strict=True)
    if not browser.is_file() or not os.access(browser, os.X_OK):
        raise ValueError("Select an installed Chromium executable")
    if times != sorted(set(times)) or not times or len(times)>16 or any(t<0 or t>60000 for t in times):
        raise ValueError("Use 1..16 distinct increasing timestamps, up to 60000 ms")
    if project.state not in ("stopped", "failed"):
        raise ValueError("Stop the project before offline capture")
    with registry.lease(project), use(registry.generation_dir(project)):
        prepare()
        selection = project.selection()
        cfg = cfg.model_copy(deep=True)
        cfg.intelligence.semantic_navigation = None
        cfg.intelligence.session_memory = None
        validate_launch(cfg, config_path, selection, require_key=False)
        # Unique output scoped to this diagnostic. Never writable shared state.
        identifier = uuid4()
        output = registry.generation_dir(project) / "captures" / identifier.hex
        output.mkdir(mode=0o700,parents=True)
        span=uuid4()
        spec = Timeline(entry=entry,browser=str(browser),output=str(output),times_ms=times,trace_id=identifier,parent_span_id=span)
        store = events(registry,project)
        store.add(host_event(identifier,"timeline","started",component="browser",trace=identifier,span_id=span))
        try:
            entry_digest = (hashlib.sha256(read_regular(selection.cwd,entry,16*1024*1024)).hexdigest()
                            if project.capabilities.goal_workflow else None)
            with collect_tools(store,identifier,registry.generation_dir(project),expect_opencode=False), \
                 tempfile.TemporaryDirectory(prefix="browser-",dir=registry.generation_dir(project)/"state") as folder, \
                 tempfile.TemporaryDirectory(prefix="mh-browser-ipc-",dir="/tmp") as tmp, \
                 socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as canary, isolation_canary() as probes:
                config = Path(folder)
                (config/"browser.json").write_text(spec.model_dump_json())
                path = str(Path(tmp)/"host.sock")
                canary.bind(path)
                canary.listen(1)
                env = runtime_env()
                env.update(HARNESS_IPC_CANARY=path,
                           HARNESS_PRIVATE_FILE_PROBES=json.dumps([*probes,*(str(key_path(n)) for n in FILES if key_path(n).exists())]))
                command = sandbox_command(cfg,selection,config,canary_path=path,browser_capture=(browser, output))
                subprocess.run(command,cwd=selection.cwd,env=env,check=True,timeout=240)
            manifest=json.loads(read_regular(output,"capture.json",64_000))
            rows=manifest["captures"]
            if len(rows)!=len(times) or manifest["functional_animation_verified"] is not False:
                raise ValueError("Invalid timeline manifest")
            for index,(row,t) in enumerate(zip(rows,times,strict=True),1):
                name=f"view-{index}.png"
                if row["file"]!=name or row["time_ms"]!=t or hashlib.sha256(read_regular(output,name,8*1024*1024)).hexdigest()!=row["sha256"]:
                    raise ValueError("Capture digest mismatch")
            store.add(host_event(identifier,"timeline","completed",component="browser",count=len(rows),trace=identifier,span_id=span))
            if project.capabilities.goal_workflow:
                from .goal_evidence import record_evidence, digest
                from .goal_workflow import HostEvidence
                unchanged=entry_digest == hashlib.sha256(read_regular(selection.cwd,entry,16*1024*1024)).hexdigest()
                record_evidence(cfg,project,HostEvidence(kind="browser",receipt=digest({"capture":manifest,"entry":entry_digest,"unchanged":unchanged}),
                    snapshot=entry_digest if unchanged else None,
                    outcome="passed" if manifest.get("webgl_available") is True and unchanged else "incomplete",
                    observation="Local capture and image digests with entry-file identity only; not proof of dependencies, motion or visual correctness."),store,identifier)
            return {"output":str(output),"captures":len(rows),"webgl_available":manifest["webgl_available"],
                    "functional_animation_verified":False,"note":"Local capture and digests only; independent gait/physics/loop tests remain necessary"}
        except Exception as exc:
            store.add(host_event(identifier,"timeline","failed",component="browser",trace=identifier,span_id=span))
            if project.capabilities.goal_workflow:
                from .goal_evidence import record_evidence, digest
                from .goal_workflow import HostEvidence
                record_evidence(cfg,project,HostEvidence(kind="browser",receipt=digest({"id":str(identifier),"error":type(exc).__name__}),
                    outcome="incomplete",observation="Browser capture unsuccessful; no visual or functional criterion is proven."),store,identifier)
            raise
