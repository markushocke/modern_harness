import argparse
import os
import json
import subprocess
from pathlib import Path
import httpx
from .sync import sync_repository
from . import knowledge_cli
from . import worker_cli

def main():
    parser=argparse.ArgumentParser(prog="harness")
    sub=parser.add_subparsers(dest="cmd",required=True)
    for name in ("up","down","status","logs","doctor"):
        sub.add_parser(name)
    idx=sub.add_parser("index"); idx.add_argument("path"); idx.add_argument("--force",action="store_true")
    search=sub.add_parser("search"); search.add_argument("query"); search.add_argument("--source")
    symbol=sub.add_parser("symbol"); symbol.add_argument("symbol"); symbol.add_argument("--source")
    remember=sub.add_parser("remember"); remember.add_argument("scope"); remember.add_argument("note")
    models=sub.add_parser("models")
    sub.add_parser("mcp", help="Run the local knowledge MCP over stdio")
    knowledge_cli.configure(sub.add_parser("knowledge", help="Inspect persistent knowledge"))
    bench=sub.add_parser("benchmark"); bench.add_argument("models", nargs="+"); bench.add_argument("--repetitions",type=int,default=2); bench.add_argument("--max-tokens",type=int,default=128); bench.add_argument("--prompt"); bench.add_argument("--tools",action="store_true")
    worker_cli.configure(sub)
    args=parser.parse_args()
    if args.cmd in ("worker", "agent", "work", "pair", "attach", "lan-check"):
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
    compose={"up":["up","-d"],"down":["down"],"status":["ps"],"logs":["logs","--tail","100"],"doctor":["config","--quiet"]}
    if args.cmd in compose:
        raise SystemExit(subprocess.call(["docker","compose",*compose[args.cmd]]))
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
