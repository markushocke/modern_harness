"""Normal project lifecycle on the trusted worker; no benchmark mode."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import shutil
import signal
import time
from uuid import uuid4, UUID

import httpx
import psutil

from .project_registry import Registry, atomic_json, revision
from .project_namespace import ProjectGrant
from .project_events import EventStore, host_event
from .project_runtime import use, prepare
from .project_capabilities import Capabilities, project_config
from .worker_config import load_config
from .credentials import load_key
from .repository import identity


def configure(sub):
    parser = sub.add_parser("project", help="Isolated project lifecycle")
    commands = parser.add_subparsers(dest="project_cmd", required=True)
    create = commands.add_parser("create")
    create.add_argument("name")
    create.add_argument("--root", required=True)
    create.add_argument("--read", action="append", default=[])
    create.add_argument("--write", action="append", default=[])
    create.add_argument("--port", type=int)
    commands.add_parser("list")
    capabilities = commands.add_parser("capabilities")
    capabilities.add_argument("name")
    capabilities.add_argument("--config")
    capabilities.add_argument("--file", help="Replace the owner policy from a local TOML file")
    checks = commands.add_parser("checks", help="Inspect or replace owner-enrolled iteration recipes")
    checks.add_argument("name")
    checks.add_argument("--config")
    choice=checks.add_mutually_exclusive_group()
    choice.add_argument("--file",help="Replace from owner-local recipe TOML")
    choice.add_argument("--clear",action="store_true",help="Remove all iteration recipes while stopped")
    goal = commands.add_parser("goal", help="Inspect or enroll the project's durable objective")
    goal.add_argument("name")
    goal.add_argument("--config")
    operations = goal.add_mutually_exclusive_group()
    operations.add_argument("--file", help="Owner objective text file, up to 4000 characters")
    operations.add_argument("--history", action="store_true")
    operations.add_argument("--review-file", help="Owner's explicit criterion assessment JSON")
    goal.add_argument("--replace", action="store_true", help="Explicitly replace an existing objective")
    explorer = commands.add_parser("explorer")
    explorer.add_argument("name")
    explorer.add_argument("--config")
    port = commands.add_parser("set-port")
    port.add_argument("name")
    port.add_argument("port", type=int)
    migration = commands.add_parser("migration-plan")
    migration.add_argument("--config")
    for action in ("migration-freeze", "migration-backup", "migration-thaw"):
        maintenance = commands.add_parser(action)
        maintenance.add_argument("--config")
        maintenance.add_argument("--confirm", action="store_true", required=True)
    restore = commands.add_parser("migration-restore-check")
    restore.add_argument("--archive", required=True)
    restore.add_argument("--out", required=True)
    restore.add_argument("--confirm", action="store_true", required=True)
    qualification = commands.add_parser("qualify", help="Run the real scoped worker/server check, without starting an agent conversation")
    qualification.add_argument("name")
    qualification.add_argument("--config")
    qualification.add_argument("--packages", action="store_true", help="Fetch and verify one pinned public archive per approved registry")
    qualification.add_argument("--vision", action="store_true", help="Render randomized local images in nono Chromium and verify model grounding")
    qualification.add_argument("--idle-confirmed", action="store_true", help="Confirm inference services are idle for the vision probe")
    browser = commands.add_parser("browser-check")
    browser.add_argument("name")
    browser.add_argument("--config")
    browser.add_argument("--entry",default="index.html")
    browser.add_argument("--browser",required=True)
    browser.add_argument("--times-ms",nargs="+",type=int,default=[0,4000,8000,12000,16000,20000])
    for action in ("start", "status", "attach", "pair", "stop", "logs", "export", "telemetry", "reset", "delete", "recover"):
        cmd = commands.add_parser(action)
        cmd.add_argument("name", nargs="?" if action in ("start", "status", "attach") else None)
        if action in ("start", "reset", "delete", "recover"):
            cmd.add_argument("--config")
        if action == "start":
            cmd.add_argument("--lan", action="store_true")
        if action in ("reset", "delete", "recover"):
            mode = cmd.add_mutually_exclusive_group(required=True)
            mode.add_argument("--plan", action="store_true")
            mode.add_argument("--confirm", action="store_true")
        if action in ("logs", "export", "telemetry"):
            cmd.add_argument("--session")
            cmd.add_argument("--component")
            cmd.add_argument("--trace",help="Select the correlated trace UUID")
            cmd.add_argument("--stage",help="Select the exact tool/stage name")
            cmd.add_argument("--producer",help="Select the event producer")
            cmd.add_argument("--conversation",help="Select the pseudonymous OpenCode conversation UUID")
        if action == "logs":
            cmd.add_argument("--follow", action="store_true")
            cmd.add_argument("--errors", action="store_true")
        if action == "export":
            cmd.add_argument("--format", choices=("zip", "jsonl"), default="zip")
            cmd.add_argument("--out")


def admin_client(cfg):
    load_key("HARNESS_PROJECT_ADMIN_KEY")
    key = os.environ["HARNESS_PROJECT_ADMIN_KEY"]
    if len(key) < 16 or key in (os.getenv("HARNESS_API_KEY"), os.getenv("HARNESS_GATEWAY_ADMIN_KEY")):
        raise ValueError("Configure an independent project administrator key")
    return httpx.Client(base_url=cfg.server.knowledge, headers={"Authorization": "Bearer " + key},
                        timeout=180, trust_env=False, follow_redirects=False)


@contextmanager
def knowledge_session(cfg, grant):
    with admin_client(cfg) as admin:
        response = admin.post("/internal/projects/session", json=grant.model_dump(mode="json"))
        response.raise_for_status()
        token = response.json().get("api_key", "")
        if not re.fullmatch(r"mh-project-[A-Za-z0-9_-]{43}", token):
            raise ValueError("Invalid project credential")
        try:
            with httpx.Client(base_url=cfg.server.knowledge, trust_env=False, timeout=10,
                              headers={"Authorization": "Bearer " + token}) as http:
                r = http.get("/internal/projects/scope")
                r.raise_for_status()
                if ProjectGrant.model_validate(r.json()) != grant:
                    raise ValueError("Knowledge did not acknowledge the exact project grant")
                from .project_runtime import KnowledgeCollector
                with KnowledgeCollector(http, "", token):
                    yield token
        finally:
            # Operator-authorized revoke also works after an expired session.
            r = admin.post("/internal/projects/revoke", json={
                "project_id": str(grant.project_id), "generation": grant.generation})
            r.raise_for_status()


def _status(registry, project):
    result = project.model_dump(mode="json")
    result["operation_active"] = registry.busy(project)
    if project.state in ("running", "starting", "stopping") and not result["operation_active"]:
        result["state"] = "interrupted"
    if result["operation_active"]:
        result["lan_ready"] = (registry.generation_dir(project) / "state/opencode-lan/session.json").is_file()
    return result


def events(registry, project):
    return EventStore(registry.generation_dir(project) / "events.db", project.scope)


def _control_path(registry, project):
    return registry.project_dir(project) / "owner.json"


def attach_control(registry, project, action):
    if not registry.busy(project):
        raise ValueError("Project has no active owner")
    with use(registry.generation_dir(project)):
        if action == "attach":
            from .opencode_attach import attach
            return attach()
        from .opencode_lan import pair
        return pair()


def stop(registry, project):
    if not registry.busy(project):
        if project.state in ("starting", "running", "stopping"):
            raise ValueError("Interrupted owner; inspect/recover explicitly")
        return {"stopped": True}
    record = json.loads(_control_path(registry, project).read_text())
    pid = record["pid"]
    if record["project_id"] != str(project.project_id) or record["generation"] != project.generation:
        raise ValueError("Project owner identity mismatch")
    if not hasattr(os, "pidfd_open") or not hasattr(signal, "pidfd_send_signal"):
        raise ValueError("Safe PID signaling unavailable; stop the foreground owner with Ctrl+C")
    try:
        fd = os.pidfd_open(pid)
    except ProcessLookupError:
        raise ValueError("Project owner disappeared; inspect/recover") from None
    try:
        process = psutil.Process(pid)
        if process.create_time() != record["created"] or process.uids().real != os.getuid():
            raise ValueError("Project owner PID was reused")
        signal.pidfd_send_signal(fd, signal.SIGINT)
    finally:
        os.close(fd)
    return {"stop_requested": True, "note": "Wait for project status stopped; shared inference is unchanged"}


def start(registry, project, *, config=None, lan=False, qualification=False, packages=False, vision=False, idle_confirmed=False):
    if (qualification and lan) or (packages and not qualification):
        raise ValueError("Invalid qualification mode")
    if project.state not in ("stopped", "failed"):
        raise ValueError("Project not stopped; inspect/recover or finish pending reset")
    skip_tools = tuple(name for name in ("session_memory","semantic_navigation")
                       if getattr(project.capabilities, name) is False)
    cfg, path = load_config(config, skip_tools=skip_tools)
    cfg, effective = project_config(cfg, project)
    if vision and (not qualification or not idle_confirmed or not effective["adaptive_visual"]):
        raise ValueError("Vision qualification requires adaptive_visual and explicit --idle-confirmed")
    if packages and not cfg.agent.package_sources:
        raise ValueError("No package registries approved by this project and worker")
    if not cfg.server.intelligence:
        raise ValueError("Projects require the scoped Intelligence Gateway")
    if lan:
        if cfg.agent.lan is None:
            raise ValueError("Configure agent.lan first")
        if project.port is None:
            # First project can use the deployment's approved default port.
            # Additional projects reserve an explicit port, never a random
            # public listener or port outside an owner's choice.
            project = registry.update(project, port=cfg.agent.lan.port)
        cfg = cfg.model_copy(deep=True)
        data = cfg.agent.lan.model_dump()
        data["port"] = project.port
        cfg.agent.lan = type(cfg.agent.lan).model_validate(data)
    selection = project.selection()
    load_key("HARNESS_API_KEY")
    load_key("HARNESS_GATEWAY_ADMIN_KEY")
    # Keep agent requests concurrent, but do not claim idle-confirmed host
    # learning while other projects may be generating. Retention and
    # retrieval of approved lessons remain enabled.
    cfg = cfg.model_copy(deep=True)
    deferred_learning = cfg.intelligence.lifecycle.learn_on_exit
    cfg.intelligence.lifecycle.learn_on_exit = False
    session_id = uuid4()
    with registry.lease(project):
        runtime = registry.generation_dir(project)
        control = _control_path(registry, project)
        if control.exists():
            raise ValueError("Stale owner receipt; inspect and recover before start")
        with use(runtime):
            prepare()
            from .worker_agent import validate_launch
            validate_launch(cfg, path, selection)
            ids = tuple(UUID(identity(c.root, runtime / "cache/identity")["repository_id"])
                        for c in selection.checkouts)
        from .iteration_checks import resolve
        check_policy=resolve(project.checks,cfg.agent.tools,goal_workflow=effective["goal_workflow"],browser_check=effective["browser_check"],
                             adaptive_vision_alias=cfg.server.model if effective["adaptive_visual"] else None)
        grant = ProjectGrant(**project.scope.model_dump(), session_id=session_id, repositories=ids,
                             public_research=cfg.intelligence.public_research,
                             learning=effective["learning"], notes=effective["notes"],
                             live_research=effective["live_research"], deep_research=effective["deep_research"],
                             visual_research=effective["visual_research"], artifact_review=effective["artifact_review"],
                             goal_workflow=effective["goal_workflow"],goal_checks=check_policy.descriptors,
                             adaptive_vision_alias=check_policy.adaptive.alias if check_policy.adaptive else None)
        project = registry.update(project, state="starting", configuration_revision=revision(cfg, project))
        atomic_json(control, {"project_id": str(project.project_id), "generation": project.generation,
                              "session_id": str(session_id), "pid": os.getpid(),
                              "created": psutil.Process().create_time()})
        store = events(registry, project)
        from importlib.metadata import version
        store.record_session(session_id, revision=project.configuration_revision,
                             model=cfg.server.model, backend=cfg.inference.backend,
                             context=cfg.agent.context, output=cfg.agent.output,
                             harness=version("modern-harness"))
        store.add(host_event(session_id, "launch", "started"))
        if qualification:
            store.add(host_event(session_id, "qualification", "started"))
            print(json.dumps({"qualification_session":str(session_id),
                              "status":"started","packages_requested":packages}),flush=True)
        if deferred_learning and not qualification:
            store.add(host_event(session_id, "automatic_idle_learning", "deferred", component="learning"))
        code = 1
        completed = False
        started = time.monotonic()
        extra = {"HARNESS_PROJECT_SESSION_ID": str(session_id), "HARNESS_PROJECT_ID": str(project.project_id),
                 "HARNESS_PROJECT_GENERATION": project.namespace, "HARNESS_PROJECT_GENERATION_NUMBER": str(project.generation),
                 "HARNESS_PROJECT_NOTES": "1" if effective["notes"] else "0",
                 "HARNESS_PROJECT_GOAL_WORKFLOW": "1" if effective["goal_workflow"] else "0",
                 "HARNESS_PROJECT_CHECKS":check_policy.model_dump_json(),
                 "HARNESS_QUALIFY_VISION":"1" if vision else "0"}
        previous = {k: os.environ.get(k) for k in extra}
        try:
            os.environ.update(extra)
            previous_report = None
            if not qualification and effective["goal_workflow"] and cfg.intelligence.lifecycle.enabled:
                from .lifecycle import latest_report
                previous_report = latest_report(selection, runtime / "state/lifecycle").get("id")
            from .tool_collector import collect_tools
            with use(runtime), collect_tools(store,session_id,runtime,expect_opencode=not qualification), knowledge_session(cfg, grant) as token, use(runtime, key=token):
                project = registry.update(project, state="running")
                from .worker_agent import launch
                if qualification:
                    code = launch(cfg, path, selection, check=True, qualification=True, qualify_packages=packages)
                elif cfg.intelligence.lifecycle.enabled:
                    from .lifecycle import run_locked
                    code = run_locked(cfg, path, selection, runtime / "state/lifecycle", lan=lan)
                else:
                    code = launch(cfg, path, selection, lan=lan)
            completed = True
            if not qualification and effective["goal_workflow"] and cfg.intelligence.lifecycle.enabled:
                try:
                    from .lifecycle import latest_report
                    from .goal_evidence import lifecycle_evidence, record_evidence
                    report = latest_report(selection, runtime / "state/lifecycle")
                    if report.get("id") and report["id"] != previous_report:
                        for receipt in lifecycle_evidence(report):
                            record_evidence(cfg,project,receipt,store,session_id)
                except (ValueError,TypeError,OSError,httpx.HTTPError,KeyError):
                    # No observation must be mistaken for successful validation.
                    store.add(host_event(session_id,"goal_evidence","incomplete",component="goal"))
        except KeyboardInterrupt:
            code = 130
            # The normal owner handles SIGINT and closes children before
            # reaching here. A missing cleanup receipt must not be hidden.
            raise
        finally:
            for k, value in previous.items():
                if value is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = value
            store.add(host_event(session_id, "launch", "completed" if completed and code == 0 else
                                 "failed" if code != 130 else "interrupted",
                                 duration_ms=int((time.monotonic()-started)*1000), count=max(0, code)))
            # An unexpected error can include an uncertain revoke/child cleanup.
            # Keep the owner receipt; explicit recover must verify process exit.
            if completed:
                control.unlink(missing_ok=True)
            registry.update(project, state="stopped" if completed else "failed")
            if qualification and not completed:
                store.add(host_event(session_id,"qualification","failed"))
        if qualification:
            from .qualification import summarize
            report = summarize(store, session_id, code, tuple(cfg.agent.package_sources) if packages else (),vision=vision)
            store.add(host_event(session_id,"qualification","completed" if report["status"]=="passed" else "incomplete"))
            print(json.dumps(report,indent=2))
            return 0 if report["status"] == "passed" else 1
        return code


def destructive(registry, project, action, config, confirm):
    plan = {"project": project.name, **project.scope.model_dump(mode="json"),
            "action": action, "operation_active": registry.busy(project),
            "removes": ["project generation knowledge, notes, lessons, outcomes, local cache, session history, events"]
            if action != "recover" else ["stale session credential and owner receipt"],
            "preserves": ["source directories", "other projects", "installed models, tools and deployment",
                          "external exports and backups"],
            "backend_kv_physical_erasure": "not established"}
    if not confirm:
        return plan
    if registry.busy(project):
        raise ValueError("Stop the project before maintenance")
    cfg, _ = load_config(config, skip_tools=("session_memory", "semantic_navigation"))
    with registry.lease(project):
        control = _control_path(registry, project)
        if action == "recover":
            if control.exists():
                record = json.loads(control.read_text())
                try:
                    proc = psutil.Process(record["pid"])
                    if proc.create_time() == record["created"]:
                        raise ValueError("Owner still exists; do not recover")
                except psutil.NoSuchProcess:
                    pass
            # Explicitly acknowledge manual verification of orphaned sandbox
            # processes before revoking; no unrelated process is killed.
            with admin_client(cfg) as admin:
                r = admin.post("/internal/projects/revoke", json=project.scope.model_dump(mode="json"))
                r.raise_for_status()
            if control.exists() and record.get("session_id"):
                from .tool_collector import recover_tools
                recover_tools(events(registry,project),UUID(record["session_id"]),registry.generation_dir(project))
            control.unlink(missing_ok=True)
            registry.update(project, state="stopped")
            return {**plan, "completed": True, "orphan_cleanup": "operator confirmation"}
        if control.exists() or project.state in ("starting", "running", "stopping"):
            raise ValueError("Owner cleanup uncertain; inspect and recover before reset/delete")
        state = "deleting" if action == "delete" else "resetting"
        if project.state not in ("stopped", "failed", state):
            raise ValueError("Finish the already pending maintenance operation")
        if project.state != state:
            project = registry.update(project, state=state)
        with admin_client(cfg) as admin:
            response = admin.post("/internal/projects/reset", params={"delete": action == "delete"},
                                  json=project.scope.model_dump(mode="json"))
            response.raise_for_status()
            result = response.json()
            if result.get("complete") is not True or result.get("generation") != (
                    project.generation if action == "delete" else project.generation + 1):
                raise RuntimeError("Server cleanup receipt does not match expected generation")
        folder = registry.generation_dir(project)
        if folder.is_symlink():
            raise ValueError("Unexpected generation directory symlink")
        if folder.exists():
            shutil.rmtree(folder)
        if action == "delete":
            registry.remove(project)
        else:
            registry.update(project, generation=project.generation+1, state="stopped",
                            configuration_revision=None)
        return {**plan, "completed": True, "server": result}


def run(args):
    registry = Registry()
    action = args.project_cmd
    if action == "create":
        return registry.create(args.name, args.root, reads=args.read, writes=args.write,
                               port=args.port).model_dump(mode="json")
    if action == "list":
        return [_status(registry, p) for p in registry.list()]
    if action == "migration-plan":
        cfg, _ = load_config(args.config, skip_tools=("session_memory", "semantic_navigation"))
        with admin_client(cfg) as admin:
            response = admin.get("/internal/projects/legacy-inventory")
            response.raise_for_status()
            return {"legacy": response.json(), "local_state_untouched": True,
                    "projects": [{"name": p.name, "active": registry.busy(p)} for p in registry.list()],
                    "purge_performed": False,
                    "next": "Stop legacy writers; verify coordinated backup/restore before retiring legacy data."}
    if action in ("migration-freeze", "migration-backup", "migration-thaw"):
        cfg, _ = load_config(args.config, skip_tools=("session_memory", "semantic_navigation"))
        with admin_client(cfg) as admin:
            response = admin.post("/internal/projects/" + action.replace("migration-", "legacy-"))
            response.raise_for_status()
            return response.json()
    if action == "migration-restore-check":
        from .legacy_migration import restore_check
        return restore_check(args.archive, args.out)
    project = registry.get(args.name)
    if action == "capabilities":
        import tomllib
        chosen = project.capabilities
        if args.file:
            with Path(args.file).expanduser().open("rb") as file:
                chosen = Capabilities.model_validate(tomllib.load(file))
        candidate = project.model_copy(update={"capabilities": chosen})
        skip = tuple(n for n in ("session_memory","semantic_navigation") if getattr(chosen,n) is False)
        cfg, _ = load_config(args.config, skip_tools=skip)
        _, effective = project_config(cfg, candidate)
        if args.file:
            with registry.lease(project):
                if project.state not in ("stopped","failed") or _control_path(registry,project).exists():
                    raise ValueError("Stop/recover project before editing capabilities")
                registry.update(project, capabilities=chosen, configuration_revision=None)
        return {"project": project.name,"configured":chosen.model_dump(exclude_none=True),"effective":effective,
                "note":"Changing public-research access of an already enrolled generation requires reset"}
    if action == "checks":
        import tomllib
        from .iteration_checks import CheckPolicy,MAX_CONFIG
        policy=project.checks
        if args.file:
            path=Path(args.file).expanduser()
            if path.stat().st_size>MAX_CONFIG:
                raise ValueError("Check file exceeds size limit")
            policy=CheckPolicy.model_validate(tomllib.loads(path.read_text(encoding="utf-8")))
        elif args.clear:
            policy=CheckPolicy()
        candidate=project.model_copy(update={"checks":policy})
        skip=tuple(n for n in ("session_memory","semantic_navigation") if getattr(candidate.capabilities,n) is False)
        cfg,_=load_config(args.config,skip_tools=skip)
        _,effective=project_config(cfg,candidate)
        if args.file or args.clear:
            with registry.lease(project):
                if project.state not in ("stopped","failed") or _control_path(registry,project).exists():
                    raise ValueError("Stop/recover project before editing checks")
                registry.update(project,checks=policy,configuration_revision=None)
        return {"project":project.name,"configured":policy.model_dump(mode="json"),"effective":effective["goal_checks"],
                "note":"Checks gate advisory progress only; host/owner verification remains separate."}
    if action == "goal":
        from .goal_workflow import Change, Objective, OwnerReview, MAX_OBJECTIVE
        from pydantic import TypeAdapter
        from .goal_evidence import owner_request
        cfg,_ = load_config(args.config,skip_tools=("session_memory","semantic_navigation"))
        if not (args.file or args.review_file):
            return owner_request(cfg,project,history=args.history)
        if not project.capabilities.goal_workflow:
            raise ValueError("Enable goal_workflow in the owner project capabilities first")
        with registry.lease(project):
            if project.state not in ("stopped","failed") or _control_path(registry,project).exists():
                raise ValueError("Stop/recover the project before changing an owner objective")
            old = owner_request(cfg,project)["goal"]
            rev = old["revision"] if old else 0
            if args.file:
                if old and not args.replace:
                    raise ValueError("An objective already exists; explicitly use --replace to supersede it")
                path = Path(args.file).expanduser()
                if path.stat().st_size > MAX_OBJECTIVE*4:
                    raise ValueError("Objective file exceeds size limit")
                text=TypeAdapter(Objective).validate_python(path.read_text(encoding="utf-8"))
                change=Change(revision=rev,action="owner_set",objective=text)
            else:
                path=Path(args.review_file).expanduser()
                if path.stat().st_size > 4096:
                    raise ValueError("Review file exceeds size limit")
                change=Change(revision=rev,action="owner_review",review=OwnerReview.model_validate_json(path.read_bytes()))
            return owner_request(cfg,project,change=change)
    if action == "explorer":
        cfg, _ = load_config(args.config, skip_tools=("session_memory","semantic_navigation"))
        with admin_client(cfg) as admin:
            response = admin.post("/internal/projects/viewer", json=project.scope.model_dump(mode="json"))
            response.raise_for_status()
            return {"url":cfg.server.knowledge.rstrip("/")+"/explorer", **response.json()}
    if action == "browser-check":
        if not project.capabilities.browser_check:
            raise ValueError("Project browser-check capability is disabled")
        from .project_browser import qualify
        cfg,path=load_config(args.config,skip_tools=("session_memory","semantic_navigation"))
        return qualify(registry,project,cfg,path,args.entry,args.browser,args.times_ms)
    if action == "set-port":
        with registry.lease(project):
            if project.state not in ("stopped", "failed") or _control_path(registry, project).exists():
                raise ValueError("Stop/recover project before changing LAN port")
            return registry.update(project, port=args.port).model_dump(mode="json")
    if action == "status":
        return _status(registry, project)
    if action == "qualify":
        return start(registry, project, config=args.config, qualification=True, packages=args.packages, vision=args.vision, idle_confirmed=args.idle_confirmed)
    if action == "start":
        return start(registry, project, config=args.config, lan=args.lan)
    if action in ("attach", "pair"):
        return attach_control(registry, project, action)
    if action == "stop":
        return stop(registry, project)
    if action in ("reset", "delete", "recover"):
        return destructive(registry, project, action, args.config, args.confirm)
    store = events(registry, project)
    filters = {name:getattr(args,name,None) for name in ("session","component","trace","stage","producer","conversation")}
    if action == "telemetry":
        return store.telemetry_summary(**filters)
    if action == "logs":
        after = 0
        while True:
            rows, lost = store.snapshot(**filters,after=after,errors=args.errors)
            for row in rows:
                print(json.dumps(row), flush=True)
                after = row["id"]
            if not args.follow:
                if lost:
                    print(json.dumps({"known_lost": lost}), flush=True)
                return None
            time.sleep(.5)
    if action == "export":
        if args.format == "zip":
            path = args.out or f"{project.name}-g{project.generation}-{int(time.time())}.zip"
            return {"output": path, **store.bundle(path,**filters)}
        rows, lost = store.snapshot(**filters)
        raw = "".join(json.dumps(row)+"\n" for row in rows)
        if args.out:
            with Path(args.out).open("x") as f:
                f.write(raw)
            return {"events": len(rows), "known_lost": lost, "output": args.out}
        print(raw, end="")
        return None
    raise ValueError("Unknown project operation")


def legacy_adapter(args):
    """Registered names/roots use the same project lifecycle, not global state."""
    from .worker_services import state_dir
    folder = state_dir().parent / "projects-v1"
    if not (folder / "registry.json").is_file():
        return False, None
    registry = Registry(folder)
    if args.cmd in ("attach", "pair"):
        active = [p for p in registry.list() if registry.busy(p) and
                  (registry.generation_dir(p) / "state/opencode-lan/session.json").is_file()]
        if active:
            if len(active) != 1:
                raise ValueError("Multiple project LAN sessions; use harness project attach/pair NAME")
            return True, attach_control(registry, active[0], args.cmd)
        return False, None
    if args.cmd not in ("agent", "work"):
        return False, None
    if args.workspace is not None:
        # Legacy workspaces are not implicitly imported into a project.
        return False, None
    value = args.project
    try:
        project = registry.get(value) if value and not Path(value).expanduser().exists() else registry.get(
            cwd=Path(value or ".").expanduser())
    except ValueError:
        return False, None
    if args.check or args.no_lifecycle or args.no_session_memory or args.no_live_research:
        raise ValueError("Use harness project start and the enrolled project's capability configuration")
    return True, start(registry, project, config=args.config, lan=args.lan)


def refuse_legacy_overlap(selection):
    from .worker_services import state_dir
    from .project_registry import overlaps
    folder = state_dir().parent / "projects-v1"
    if not (folder / "registry.json").is_file():
        return
    for project in Registry(folder).list():
        if any(overlaps(c.root, Path(r.root)) and "write" in (c.access, r.access)
               for c in selection.checkouts for r in project.resources):
            raise ValueError("Legacy checkout overlaps an enrolled project; use harness project start NAME")
