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
    idx=sub.add_parser("index"); idx.add_argument("path")
    search=sub.add_parser("search"); search.add_argument("query")
    remember=sub.add_parser("remember"); remember.add_argument("scope"); remember.add_argument("note")
    args=parser.parse_args()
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
            namespace=url+"|"+str(root)
            previous=data.get(namespace,{})
            current={}
            for source,digest,fragments in documents(root):
                current[source]=digest
                if previous.get(source)!=digest:
                    client.put("/knowledge/source",json={"source":source,"fragments":[f.model_dump() for f in fragments]}).raise_for_status()
                    print(source)
            for source in previous.keys()-current.keys():
                client.put("/knowledge/source",json={"source":source,"fragments":[]}).raise_for_status()
            data[namespace]=current
            tmp=state.with_suffix(".tmp"); tmp.write_text(json.dumps(data)); tmp.replace(state)
        else:
            response=client.post("/knowledge/search",json={"query":args.query}) if args.cmd=="search" else client.post("/memory",json={"scope":args.scope,"note":args.note})
            response.raise_for_status()
            print(json.dumps(response.json(),indent=2,ensure_ascii=False))
