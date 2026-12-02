import argparse
import os
import json
import subprocess
from pathlib import Path
import httpx
from .indexer import documents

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
    bench=sub.add_parser("benchmark"); bench.add_argument("models", nargs="+"); bench.add_argument("--repetitions",type=int,default=2); bench.add_argument("--max-tokens",type=int,default=128); bench.add_argument("--prompt"); bench.add_argument("--tools",action="store_true")
    args=parser.parse_args()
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
            state=Path.home()/".cache/modern-harness/index.json"
            state.parent.mkdir(parents=True,exist_ok=True)
            data=json.loads(state.read_text()) if state.exists() else {}
            info=client.get("/knowledge/info"); info.raise_for_status()
            namespace=url+"|"+info.json()["collection"]+"|"+str(root)
            previous=data.get(namespace,{})
            current={}
            for source,digest,fragments in documents(root):
                current[source]=digest
                if args.force or previous.get(source)!=digest:
                    client.put("/knowledge/source",json={"source":source,"fragments":[f.model_dump() for f in fragments]}).raise_for_status()
                    print(source)
            for source in previous.keys()-current.keys():
                client.put("/knowledge/source",json={"source":source,"fragments":[]}).raise_for_status()
            data[namespace]=current
            tmp=state.with_suffix(".tmp"); tmp.write_text(json.dumps(data)); tmp.replace(state)
        else:
            if args.cmd=="search":
                response=client.post("/knowledge/search",json={"query":args.query,"source":args.source})
            elif args.cmd=="symbol":
                response=client.post("/knowledge/symbol",json={"symbol":args.symbol,"source":args.source})
            else:
                response=client.post("/memory",json={"scope":args.scope,"note":args.note})
            response.raise_for_status()
            print(json.dumps(response.json(),indent=2,ensure_ascii=False))
