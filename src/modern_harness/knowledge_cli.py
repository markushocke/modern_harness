"""Human-readable inventory and exact source inspection through the authenticated REST API."""
import json
from .knowledge_client import client, request


def configure(parser):
    sub = parser.add_subparsers(dest="knowledge_cmd", required=True)
    for name in ("stats", "repositories", "sources", "notes", "inspect", "search", "symbol"):
        p = sub.add_parser(name)
        p.add_argument("--repository-id", help="Checkout ID from repositories; 'legacy' for unscoped sources")
        if name in ("sources", "notes", "inspect"):
            p.add_argument("--offset", type=int, default=0)
            p.add_argument("--limit", type=int, default=50)
        if name == "inspect":
            p.add_argument("source")
        if name in ("search", "symbol"):
            p.add_argument("query")
            p.add_argument("--source")
        if name == "notes":
            p.add_argument("--query", default="")


def run(args):
    with client() as http:
        rid = args.repository_id
        params = {"repository_id": rid} if rid else {}
        cmd = args.knowledge_cmd
        if cmd in ("stats", "repositories"):
            data = request(http, "GET", "/knowledge/statistics", params=params)
            if cmd == "repositories":
                data = data["repositories"]
        elif cmd == "sources":
            data = request(http, "GET", "/knowledge/sources", params={
                **params, "offset": args.offset, "limit": args.limit})
        elif cmd == "inspect":
            if not rid:
                raise ValueError("Select --repository-id (including 'legacy') from sources")
            data = request(http, "POST", "/knowledge/inspect", json={
                "repository_id": rid, "source": args.source, "offset": args.offset, "limit": args.limit})
        elif cmd == "notes":
            data = request(http, "GET", "/memory/search", params={
                **({"scope": rid} if rid else {}), "query": args.query, "offset": args.offset, "limit": args.limit})
        else:
            data = request(http, "POST", "/knowledge/" + cmd, json={
                ("query" if cmd == "search" else "symbol"): args.query,
                "source": args.source, **params})
    print(json.dumps(data, indent=2, ensure_ascii=False))
