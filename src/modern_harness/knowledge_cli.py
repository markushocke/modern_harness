"""Human-readable inventory and exact source inspection through the authenticated REST API."""
import json
import os
import getpass
from pathlib import Path
from .knowledge_client import client, request


def configure(parser):
    sub = parser.add_subparsers(dest="knowledge_cmd", required=True)
    propose = sub.add_parser("propose", help="Submit evidence-bound candidate JSON for review")
    propose.add_argument("file")
    review = sub.add_parser("review", help="Approve or reject a pending candidate (operator only)")
    review.add_argument("id", type=int)
    review.add_argument("decision", choices=["approved", "rejected"])
    resolve = sub.add_parser("resolve", help="Submit operator-revised public conflict as new pending candidate")
    resolve.add_argument("id", type=int)
    resolve.add_argument("file")
    lessons = sub.add_parser("lessons", help="Inspect candidate lessons and evidence freshness")
    lessons.add_argument("--repository-id")
    lessons.add_argument("--offset", type=int, default=0)
    lessons.add_argument("--limit", type=int, default=30)
    outcomes = sub.add_parser("outcomes", help="Inspect trusted host-observed session reports")
    outcomes.add_argument("--repository-id")
    outcomes.add_argument("--offset", type=int, default=0)
    outcomes.add_argument("--limit", type=int, default=25)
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
        rid = getattr(args, "repository_id", None)
        params = {"repository_id": rid} if rid else {}
        cmd = args.knowledge_cmd
        if cmd == "propose":
            path = Path(args.file)
            if path.stat().st_size > 64_000:
                raise ValueError("Candidate JSON too large")
            data = request(http, "POST", "/learning/candidates", json=json.loads(path.read_text()))
        elif cmd in ("review", "resolve"):
            review_key = os.getenv("HARNESS_REVIEW_KEY") or getpass.getpass("Independent operator review key: ")
            if not review_key:
                raise ValueError("Review key required")
            if cmd == "resolve":
                path = Path(args.file)
                if path.stat().st_size > 64_000:
                    raise ValueError("Resolution JSON too large")
                body = json.loads(path.read_text())
            else:
                body = {"decision": args.decision}
            data = request(http, "POST", f"/learning/candidates/{args.id}/{cmd}",
                           json=body, headers={"X-Harness-Review-Key": review_key})
        elif cmd == "outcomes":
            data = request(http, "GET", "/intelligence/outcomes", params={**params, "offset": args.offset, "limit": args.limit})
        elif cmd == "lessons":
            data = request(http, "GET", "/learning/candidates", params={
                **params, "offset": args.offset, "limit": args.limit})
        elif cmd in ("stats", "repositories"):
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
