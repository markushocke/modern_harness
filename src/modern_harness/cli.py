import argparse
import os
import json
import subprocess
from pathlib import Path
import httpx
from .sync import sync_repository
from . import knowledge_cli
from . import worker_cli, deployment_cli

def main():
    parser=argparse.ArgumentParser(prog="harness")
    sub=parser.add_subparsers(dest="cmd",required=True)
    for name in ("up","down","status","logs","doctor","start","stop","restart"):
        p = sub.add_parser(name)
        p.add_argument("--config")
        p.add_argument("--host")
        if name in ("logs", "start", "stop", "restart"):
            p.add_argument("service")
        if name in ("stop", "restart"):
            p.add_argument("--allow-disruption", action="store_true")
        if name == "up":
            p.add_argument("--source")
            p.add_argument("--install", action="store_true")
            p.add_argument("--adopt-existing", action="store_true")
    deployment_cli.configure(sub)
    idx=sub.add_parser("index"); idx.add_argument("path"); idx.add_argument("--force",action="store_true")
    search=sub.add_parser("search"); search.add_argument("query"); search.add_argument("--source")
    symbol=sub.add_parser("symbol"); symbol.add_argument("symbol"); symbol.add_argument("--source")
    remember=sub.add_parser("remember"); remember.add_argument("scope"); remember.add_argument("note")
    models=sub.add_parser("models")
    sub.add_parser("mcp", help="Run the local knowledge MCP over stdio")
    knowledge_cli.configure(sub.add_parser("knowledge", help="Inspect persistent knowledge"))
    bench=sub.add_parser("benchmark"); bench.add_argument("models", nargs="+"); bench.add_argument("--repetitions",type=int,default=2); bench.add_argument("--max-tokens",type=int,default=128); bench.add_argument("--prompt"); bench.add_argument("--tools",action="store_true")
    worker_cli.configure(sub)
    from . import project_cli
    project_cli.configure(sub)
    from . import inference_diagnostics
    inference_diagnostics.configure(sub)
    from . import research_cli
    research_cli.configure(sub.add_parser("research", help="Operator-only public research"))
    intelligence = sub.add_parser("intelligence", help="Inspect opt-in code intelligence capabilities")
    intelligence.add_argument("action", choices=["status", "benchmark-context", "setup", "graph-snapshot", "graph-import", "graph-status", "learn", "verify", "lifecycle-status", "history", "gateway-check", "benchmark-model", "benchmark-code", "benchmark-research", "qualify-research", "score-research", "funes-setup", "benchmark-memory"])
    intelligence.add_argument("project", nargs="?")
    intelligence.add_argument("--workspace")
    intelligence.add_argument("--repository")
    intelligence.add_argument("--config")
    intelligence.add_argument("--cases", help="JSON gold cases for benchmark-context")
    intelligence.add_argument("--report", help="Locally scored paired research benchmark report")
    intelligence.add_argument("--max-chars", type=int, default=12000)
    intelligence.add_argument("--repetitions", type=int, default=2)
    intelligence.add_argument("--max-tokens", type=int, default=256)
    intelligence.add_argument("--limit", type=int, default=25)
    intelligence.add_argument("--serena-version", default="2.1.0")
    intelligence.add_argument("--clangd", default="clangd-18")
    intelligence.add_argument("--python", default="/usr/bin/python3")
    intelligence.add_argument("--prepare-project", action="store_true")
    intelligence.add_argument("--install-only", action="store_true")
    intelligence.add_argument("--funes-binary", help="Local verified Funes release binary")
    intelligence.add_argument("--funes-sha256", help="Expected release binary SHA-256")
    intelligence.add_argument("--funes-version", default="1.14.0")
    intelligence.add_argument("--funes-model-cache", help="Dedicated model-only cache")
    intelligence.add_argument("--download-models", action="store_true", help="Explicit host-side synthetic Funes model prewarm")
    intelligence.add_argument("--live-research", action="store_true", help="Opt-in public live research for gateway-check or benchmark-research (no retention)")
    intelligence.add_argument("--query", help="Learning focus or gateway-check query")
    intelligence.add_argument("--idle-confirmed", action="store_true", help="Operator confirms model is idle")
    intelligence.add_argument("--store", action="store_true", help="Store extracted candidates as pending")
    intelligence.add_argument("--index", help="SCIP print --json output")
    intelligence.add_argument("--snapshot", help="Snapshot JSON captured before indexing")
    intelligence.add_argument("--verification-spec", help="Operator JSON build/test argv with a fresh JUnit path")
    sub.add_parser("_verify", help=argparse.SUPPRESS).add_argument("spec")
    sub.add_parser("_project_capture", help=argparse.SUPPRESS).add_argument("spec")
    sub.add_parser("_graph_build", help=argparse.SUPPRESS).add_argument("spec")
    sub.add_parser("_code_graph", help=argparse.SUPPRESS)
    sub.add_parser("_semantic_navigation", help=argparse.SUPPRESS).add_argument("session")
    sub.add_parser("_agent_refresh", help=argparse.SUPPRESS)
    sub.add_parser("_index_watch", help=argparse.SUPPRESS)
    sub.add_parser("_session_memory_mcp", help=argparse.SUPPRESS).add_argument("spec")
    sub.add_parser("_session_memory_index", help=argparse.SUPPRESS).add_argument("spec")
    args=parser.parse_args()
    if args.cmd in {"deploy", "key", "up", "down", "status", "logs", "doctor", "start", "stop", "restart"}:
        try:
            raise SystemExit(deployment_cli.run(args) or 0)
        except (ValueError, RuntimeError, OSError, httpx.HTTPError, subprocess.SubprocessError) as exc:
            parser.exit(1, f"harness: {exc}\n")
    if args.cmd == "inference":
        try:
            raise SystemExit(inference_diagnostics.diagnostics(args))
        except (ValueError, RuntimeError, OSError, httpx.HTTPError, subprocess.SubprocessError) as exc:
            parser.exit(1, f"harness: {exc}\n")
    if args.cmd == "project":
        try:
            result = project_cli.run(args)
            if type(result) is int:
                raise SystemExit(result)
            if result is not None:
                print(json.dumps(result, indent=2))
        except KeyboardInterrupt:
            raise SystemExit(130)
        except (ValueError, RuntimeError, OSError, httpx.HTTPError, subprocess.SubprocessError) as exc:
            parser.exit(1, f"harness: {exc}\n")
        return
    if args.cmd == "research":
        research_cli.run(args)
        return
    if args.cmd == "intelligence":
        from .intelligence import status
        from .worker_config import load_config
        from .worker_agent import managed_cache
        from .workspaces import resolve
        try:
            skip = ("session_memory", "semantic_navigation") if args.action in ("setup", "funes-setup") else ()
            cfg, config_path = load_config(args.config, skip_tools=skip)
            selection = resolve(cfg, args.project, args.workspace, args.repository)
            if args.action == "lifecycle-status":
                from .lifecycle import latest_report
                result = latest_report(selection)
            elif args.action == "history":
                from .lifecycle import history
                result = history(selection, limit=args.limit)
            elif args.action == "funes-setup":
                if not args.funes_binary or not args.funes_sha256:
                    raise ValueError("funes-setup requires --funes-binary and --funes-sha256")
                from .session_memory_setup import setup
                from .lifecycle import session_lock
                with session_lock():
                    result = setup(config_path, selection, managed_cache(), binary=args.funes_binary,
                                   sha256=args.funes_sha256, version=args.funes_version,
                                   model_cache=args.funes_model_cache, download_models=args.download_models,
                                   enable=not args.install_only)
            elif args.action == "benchmark-memory":
                if not args.cases:
                    raise ValueError("benchmark-memory requires --cases")
                from .session_memory import benchmark
                from .lifecycle import session_lock
                with session_lock():
                    result = benchmark(cfg, config_path, selection, args.cases)
            elif args.action == "benchmark-code":
                if not args.cases:
                    raise ValueError("benchmark-code requires --cases")
                from .coding_benchmark import compare, load_cases
                from .lifecycle import session_lock
                cases, folder = load_cases(args.cases)
                with session_lock():
                    result = compare(cfg, config_path, selection, managed_cache(), cases, folder,
                                     repetitions=args.repetitions, max_tokens=args.max_tokens,
                                     idle_confirmed=args.idle_confirmed)
            elif args.action == "qualify-research":
                from .research_qualification import qualify
                from .lifecycle import session_lock
                with session_lock():
                    result = qualify(cfg, selection, idle_confirmed=args.idle_confirmed)
            elif args.action == "score-research":
                if not args.report:
                    raise ValueError("score-research requires --report")
                from .research_benchmark import score_report
                result = score_report(args.report)
            elif args.action == "benchmark-research":
                if not args.cases:
                    raise ValueError("benchmark-research requires --cases")
                from .research_benchmark import compare, load_cases
                from .lifecycle import session_lock
                with session_lock():
                    result = compare(cfg, selection, managed_cache(), load_cases(args.cases),
                                     repetitions=args.repetitions, max_tokens=args.max_tokens,
                                     idle_confirmed=args.idle_confirmed, public_confirmed=args.live_research)
            elif args.action == "benchmark-model":
                if not args.cases:
                    raise ValueError("benchmark-model requires --cases")
                from .model_benchmark import compare, load_cases
                from .lifecycle import session_lock
                with session_lock():
                    result = compare(cfg, selection, managed_cache(), load_cases(args.cases),
                                     repetitions=args.repetitions, max_tokens=args.max_tokens,
                                     idle_confirmed=args.idle_confirmed)
            elif args.action == "status":
                result = status(cfg, selection, managed_cache())
            elif args.action.startswith("graph-"):
                from .code_graph import Graph, snapshot, import_graph
                if args.action == "graph-snapshot":
                    result = snapshot(selection, cache=managed_cache())
                elif args.action == "graph-status":
                    result = Graph(selection, managed_cache()).status()
                else:
                    if not args.index or not args.snapshot:
                        raise ValueError("graph-import requires --index and --snapshot")
                    result = import_graph(selection, args.index, args.snapshot, cache=managed_cache())
            elif args.action == "verify":
                if not args.verification_spec:
                    raise ValueError("verify requires --verification-spec")
                from .verification import verify, load_spec
                result = verify(cfg, config_path, selection, load_spec(args.verification_spec))
                if not result["verified"]:
                    print(json.dumps(result, indent=2))
                    raise SystemExit(1)
            elif args.action == "gateway-check":
                if not args.query:
                    raise ValueError("gateway-check requires --query")
                from .gateway_session import gateway_check
                result = gateway_check(cfg, selection, managed_cache(), args.query, idle_confirmed=args.idle_confirmed, live_research=args.live_research)
                if not result["verified"]:
                    print(json.dumps(result, indent=2))
                    raise SystemExit(1)
            elif args.action == "learn":
                if not args.query:
                    raise ValueError("learn requires --query")
                from .credentials import load_key
                from .learning_extract import extract
                from .worker_mcp import WorkerKnowledge
                load_key("HARNESS_API_KEY")
                worker = WorkerKnowledge(selection.cwd, cfg.server.knowledge, os.environ["HARNESS_API_KEY"], selection=selection)
                result = extract(worker, cfg.server.gateway, cfg.server.model, args.query,
                                 store=args.store, idle_confirmed=args.idle_confirmed, cache=managed_cache())
            elif args.action == "setup":
                from .intelligence_setup import setup
                result = setup(config_path, selection, managed_cache(), version=args.serena_version,
                               clangd=args.clangd, python=args.python, enable=not args.install_only,
                               prepare_project=args.prepare_project)
            else:
                if not args.cases:
                    raise ValueError("benchmark-context requires --cases")
                from .credentials import load_key
                from .context_benchmark import evaluate, load_cases
                from .worker_mcp import WorkerKnowledge
                cases = load_cases(args.cases)
                load_key("HARNESS_API_KEY")
                worker = WorkerKnowledge(selection.cwd, cfg.server.knowledge, os.environ["HARNESS_API_KEY"],
                                         selection=selection)
                result = evaluate(worker, cases, args.max_chars)
            print(json.dumps(result, indent=2))
        except (ValueError, RuntimeError, OSError, httpx.HTTPError, subprocess.SubprocessError) as exc:
            parser.exit(1, f"harness: {exc}\n")
        return
    if args.cmd == "_project_capture":
        from .project_browser import capture_inside
        return capture_inside(args.spec)
    if args.cmd == "_graph_build":
        from .graph_build import run_inside
        return run_inside(args.spec)
    if args.cmd == "_verify":
        from .verification import run_inside
        return run_inside(args.spec)
    if args.cmd == "_code_graph":
        from .code_graph import run
        return run()
    if args.cmd in ("_session_memory_mcp", "_session_memory_index"):
        from .session_memory import run_mcp, run_maintenance
        return (run_mcp if args.cmd == "_session_memory_mcp" else run_maintenance)(args.spec)
    if args.cmd == "_index_watch":
        from .index_watch import run
        return run()
    if args.cmd == "_agent_refresh":
        from .worker_agent import check_ipc
        from .intelligence import refresh_inside
        check_ipc()
        return refresh_inside()
    if args.cmd == "_semantic_navigation":
        from .intelligence import run_navigation
        return run_navigation(args.session)
    if args.cmd in ("worker", "agent", "work", "pair", "attach", "lan-check", "index-status"):
        try:
            raise SystemExit(worker_cli.run(args) or 0)
        except (ValueError, RuntimeError, OSError, httpx.HTTPError, subprocess.SubprocessError) as exc:
            parser.exit(1, f"harness: {exc}\n")
    if args.cmd in ("_agent_lan", "_agent_attach"):
        from .worker_agent import check_ipc
        from .opencode_lan import run_owned, serve_inside
        from .opencode_attach import attach_inside
        try:
            check_ipc()
            fn = serve_inside if args.cmd == "_agent_lan" else attach_inside
            from .index_watch import owned_watcher
            from .intelligence import session_settings
            settings = session_settings() if args.cmd == "_agent_lan" else {}
            with owned_watcher(bool(settings.get("auto_index"))):
                raise SystemExit(run_owned(fn(args.executable, args.socket)))
        except (ValueError, RuntimeError, OSError, httpx.HTTPError, subprocess.SubprocessError) as exc:
            parser.exit(1, f"harness: {exc}\n")
    if args.cmd == "_agent_start":
        from .worker_agent import start_inside
        return start_inside(args.executable)
    if args.cmd == "_agent_check":
        from .worker_agent import check_inside
        return check_inside()
    if args.cmd in {"knowledge", "models", "benchmark", "index", "search", "symbol", "remember"}:
        from .credentials import configure_client
        try:
            configure_client()
        except (ValueError, OSError) as exc:
            parser.exit(1, f"harness: {exc}\n")
    if args.cmd == "knowledge":
        return knowledge_cli.run(args)
    if args.cmd == "mcp":
        from .worker_mcp import run
        run()
        return
    if args.cmd in {"models","benchmark"}:
        from .inference import list_models, benchmark, PROMPT
        if args.cmd=="benchmark" and (args.repetitions<1 or args.max_tokens<1): parser.error("positive repetitions and max-tokens required")
        gateway=os.getenv("HARNESS_GATEWAY_URL","http://127.0.0.1:4000/v1").rstrip("/")
        with httpx.Client(base_url=gateway+"/",headers={"Authorization":"Bearer "+os.environ["HARNESS_API_KEY"]},timeout=650) as client:
            result=list_models(client) if args.cmd=="models" else benchmark(client,args.models,args.repetitions,args.prompt or PROMPT,args.max_tokens,args.tools)
            print(json.dumps(result,indent=2))
        return
    url=os.getenv("HARNESS_URL","http://127.0.0.1:8001").rstrip("/")
    headers={"Authorization":"Bearer "+os.environ["HARNESS_API_KEY"]}
    with httpx.Client(base_url=url,headers=headers,timeout=600) as client:
        if args.cmd=="index":
            root=Path(args.path).resolve()
            if not root.is_dir(): parser.error("index requires a directory")
            sync_repository(client, root, force=args.force, on_change=print)
        else:
            if args.cmd=="search":
                response=client.post("/knowledge/search",json={"query":args.query,"source":args.source})
            elif args.cmd=="symbol":
                response=client.post("/knowledge/symbol",json={"symbol":args.symbol,"source":args.source})
            else:
                response=client.post("/memory",json={"scope":args.scope,"note":args.note})
            response.raise_for_status()
            print(json.dumps(response.json(),indent=2,ensure_ascii=False))

if __name__ == "__main__":
    main()
