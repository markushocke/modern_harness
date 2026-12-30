"""Worker and agent entry points, shared host configuration."""
import json
import os
import time
import httpx
from .worker_config import load_config
from .credentials import load_key, save_key
from .worker_services import Services, plan
from .worker_agent import launch, validate_launch
from .workspaces import resolve


def configure(sub):
    worker = sub.add_parser("worker", help="Legacy credential command; use deploy for service management")
    worker.add_argument("--config")
    commands = worker.add_subparsers(dest="worker_cmd", required=True)
    key = commands.add_parser("set-key", help="Save a private credential for subsequent starts")
    keys = key.add_mutually_exclusive_group()
    keys.add_argument("--inference", action="store_true", help="Backend key for doctor, not passed to OpenCode")
    keys.add_argument("--research", action="store_true", help="Independent broker key, never passed to OpenCode")
    keys.add_argument("--gateway", action="store_true", help="Independent gateway administrator key, host only")
    for name in ("up", "down", "status", "logs", "doctor"):
        commands.add_parser(name)
    for name in ("agent", "work"):
        agent = sub.add_parser(name, help="Start OpenCode inside nono" if name == "agent" else "Prepare worker and start sandboxed OpenCode")
        agent.add_argument("project", nargs="?", help="Single checkout (default: current directory)")
        agent.add_argument("--workspace", help="Named checkout group from harness.toml")
        agent.add_argument("--repository", help="Start in this approved checkout instead of the workspace primary")
        agent.add_argument("--config")
        agent.add_argument("--no-live-research", action="store_true", help="Disable dynamic public research for this session; keep other lifecycle stages")
        agent.add_argument("--no-session-memory", action="store_true", help="Disable Funes capture and recall for this invocation")
        agent.add_argument("--no-lifecycle", action="store_true", help="Skip automatic lifecycle stages for this invocation")
        mode = agent.add_mutually_exclusive_group()
        mode.add_argument("--check", action="store_true", help="Check gateway and MCP from inside nono instead of starting OpenCode")
        mode.add_argument("--lan", action="store_true", help="OpenCode foreground server with explicitly configured LAN ingress")
    progress = sub.add_parser("index-status", help="Inspect worker-local background index progress")
    progress.add_argument("project", nargs="?")
    progress.add_argument("--workspace")
    progress.add_argument("--repository")
    progress.add_argument("--config")
    progress.add_argument("--watch", action="store_true", help="Display progress as it changes")
    sub.add_parser("pair", help="Generate an OpenCode app QR code for the active sandboxed LAN session")
    sub.add_parser("attach", help="Attach a sandboxed terminal client to the active LAN server")
    lan_check = sub.add_parser("lan-check", help="Verify actual LAN pairing, token access and replay denial")
    lan_check.add_argument("--ca-file", help="CA certificate for a private HTTPS deployment (otherwise system trust)")
    attach = sub.add_parser("_agent_attach", help="Internal: sandboxed terminal attachment")
    attach.add_argument("executable")
    attach.add_argument("socket")
    lan = sub.add_parser("_agent_lan", help="Internal: start the sandboxed OpenCode LAN server")
    lan.add_argument("executable")
    lan.add_argument("socket")
    sub.add_parser("_agent_check", help="Internal: inspect gateway and stdio MCP from inside the sandbox")
    sub.add_parser("_agent_start", help="Internal: verify IPC denial, then exec OpenCode").add_argument("executable")


def doctor(cfg):
    load_key("HARNESS_API_KEY")
    load_key("INFERENCE_API_KEY", required=False)
    key = os.environ.get("HARNESS_API_KEY")
    if not key:
        raise ValueError("Export HARNESS_API_KEY for the server checks")
    with httpx.Client(timeout=180, trust_env=False) as http:
        def get(url, headers=None):
            r = http.get(url, headers=headers)
            r.raise_for_status()
            return r.json()
        auth = {"Authorization": "Bearer " + key}
        info = get(cfg.server.knowledge + "/knowledge/info", auth)
        gateway = get(cfg.server.gateway + "/models", auth)
        if cfg.server.model not in {m["id"] for m in gateway["data"]}:
            raise RuntimeError(f"Gateway model not available: {cfg.server.model}")
        worker_headers = {"Authorization": "Bearer " + os.environ["INFERENCE_API_KEY"]} if os.getenv("INFERENCE_API_KEY") else None
        if cfg.manages("strata"):
            backend = get(cfg.inference.url + "/v1/models", worker_headers)
            if cfg.inference.model_id not in {m["id"] for m in backend["data"]}:
                raise RuntimeError(f"Strata model not available: {cfg.inference.model_id}")
        if cfg.embedding.enabled:
            if info["dimension"] != cfg.embedding.dimension or info["model"] != cfg.embedding.model:
                raise RuntimeError("Embedding model/dimension differs from server configuration")
        if cfg.embedding.enabled and cfg.manages("embedding"):
            response = http.post(cfg.embedding.url + "/v1/hybrid-embeddings",
                                 json={"model": cfg.embedding.model, "input": "health check", "query": True})
            response.raise_for_status()
            vector = response.json()["data"][0]
            if len(vector["embedding"]) != cfg.embedding.dimension or "sparse" not in vector:
                raise RuntimeError("Unexpected hybrid embedding response")
        print(json.dumps({"knowledge": info, "gateway_model": cfg.server.model,
                          "strata_model": cfg.inference.model_id, "checks": "passed"}, indent=2))


def run(args):
    from .project_cli import legacy_adapter
    handled, result = legacy_adapter(args)
    if handled:
        return result
    if args.cmd == "worker":
        if args.worker_cmd == "set-key":
            save_key("INFERENCE_API_KEY" if args.inference else "HARNESS_RESEARCH_KEY" if args.research else "HARNESS_GATEWAY_ADMIN_KEY" if args.gateway else "HARNESS_API_KEY")
            return 0
        raise ValueError("Use harness deploy " + ("apply" if args.worker_cmd == "up" else args.worker_cmd) + " (canonical topology)")
    if args.cmd == "pair":
        from .opencode_lan import pair
        return pair()
    if args.cmd == "attach":
        from .opencode_attach import attach
        return attach()
    if args.cmd == "lan-check":
        from .opencode_lan import lan_check
        return lan_check(args.ca_file)
    if args.cmd == "index-status":
        from .index_progress import Progress
        cfg, _ = load_config(args.config, skip_tools=("session_memory", "semantic_navigation"))
        selection = resolve(cfg, args.project, args.workspace, args.repository)
        progress = Progress(selection, cfg.server.knowledge)
        if not args.watch:
            print(json.dumps(progress.read(), indent=2))
            return 0
        previous = None
        try:
            while True:
                data = progress.read()
                if data != previous:
                    summary = ", ".join(f"{n}: {r['processed']}/{r['total'] if r['total'] is not None else '?'} ({r['state']})"
                                         for n, r in data["repositories"].items())
                    watcher = " (file watcher failed)" if data.get("watcher") == "failed" else ""
                    print(f"{data['state']}: {summary}{watcher}", flush=True)
                    previous = data
                time.sleep(0.5)  # display polling only, never service readiness
        except KeyboardInterrupt:
            return 0
    cfg, path = load_config(args.config, skip_tools=("session_memory",) if args.no_session_memory else ())
    if args.lan and cfg.agent.lan is None:
        raise ValueError("Configure [agent.lan] in harness.toml before enabling --lan")
    load_key("HARNESS_API_KEY")
    selection = resolve(cfg, args.project, args.workspace, args.repository)
    from .project_cli import refuse_legacy_overlap
    refuse_legacy_overlap(selection)
    from .intelligence_setup import prepare_navigation_project
    prepare_navigation_project(cfg.intelligence.semantic_navigation, selection)
    from .lifecycle_config import selected_live_policy
    research = cfg.intelligence.lifecycle.research
    if research and research.live and (getattr(args, "no_live_research", False)
                                      or selected_live_policy(cfg.intelligence.lifecycle, selection) is None):
        # Only the trusted worker/session projection changes, not the
        # canonical topology or other lifecycle/curated research settings.
        cfg = cfg.model_copy(deep=True)
        research = cfg.intelligence.lifecycle.research
        research.live = None
        if not (research.sources or research.topics):
            cfg.intelligence.lifecycle.research = None
    def start_services():
        from .deployment_model import load_topology
        from .deployment_runtime import Controller
        topology, _ = load_topology(path)
        print(json.dumps(Controller(topology, cfg.deployment_host).apply(daily=True), indent=2))
        doctor(cfg)
    if cfg.intelligence.lifecycle.enabled and not args.check and not args.no_lifecycle:
        from .lifecycle import run as run_lifecycle
        return run_lifecycle(cfg, path, selection, lan=args.lan,
                             start_services=start_services if args.cmd == "work" else None)
    def ordinary_launch():
        if args.cmd == "work":
            validate_launch(cfg, path, selection)
            start_services()
        if args.check and cfg.intelligence.lifecycle.enabled:
            import uuid
            return launch(cfg, path, selection, check=True, checkpoint_id=uuid.uuid4().hex)
        return launch(cfg, path, selection, check=args.check, lan=args.lan)
    if (cfg.intelligence.lifecycle.enabled or cfg.intelligence.session_memory is not None) and not args.check:
        # --no-lifecycle suppresses the maintenance stages, not the exclusion
        # of a concurrent agent during another session's local model learning.
        from .lifecycle import session_lock
        with session_lock():
            return ordinary_launch()
    return ordinary_launch()
