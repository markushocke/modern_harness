"""Operator-only public research fetch and provenance-preserving import."""
import getpass
import hashlib
import json
import os
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from .contracts import PUBLIC_RESEARCH_ID, PublicProvenance, SourceMetadata
from .indexer import chunks
from .knowledge_client import client, request
from .research import DOCUMENT_TYPES, PublicDocument, public_query, public_url, MAX_BODY


def configure(parser):
    sub = parser.add_subparsers(dest="research_cmd", required=True)
    for name in ("search", "fetch"):
        p = sub.add_parser(name)
        p.add_argument("value")
        p.add_argument("--broker", default=os.getenv("HARNESS_RESEARCH_URL"))
        if name == "fetch":
            p.add_argument("--pdf", action="store_true", help="Allow bounded PDF text extraction")
    p = sub.add_parser("ingest")
    p.add_argument("file")
    p.add_argument("--license", required=True, help="Operator-reviewed storage permission or license note")


def ingest(doc, license_note, http):
    public_url(doc.requested_url)
    public_url(doc.canonical_url)
    if doc.retrieved_at.utcoffset() is None or doc.content_type not in DOCUMENT_TYPES:
        raise ValueError("Invalid public document provenance")
    if hashlib.sha256(doc.text.encode()).hexdigest() != doc.text_sha256:
        raise ValueError("Public document text digest mismatch")
    if not license_note.strip():
        raise ValueError("Explicit license/storage review required")
    provenance = PublicProvenance(**doc.model_dump(exclude={"text", "retrieved_at"}),
                                  retrieved_at=doc.retrieved_at.isoformat(), license_note=license_note)
    metadata = SourceMetadata(repository_id=PUBLIC_RESEARCH_ID, repository_name="Public research",
        repository_root="public-research", relative_path=doc.canonical_url, digest=doc.text_sha256,
        public_source=provenance)
    return request(http, "PUT", "/knowledge/source", json={"source": doc.canonical_url,
        "metadata": metadata.model_dump(), "fragments": [f.model_dump() for f in chunks(doc.canonical_url, doc.text)]})


def run(args):
    if args.research_cmd == "ingest":
        path = Path(args.file)
        if path.stat().st_size > MAX_BODY:
            raise ValueError("Public document JSON exceeds byte budget")
        doc = PublicDocument.model_validate_json(path.read_bytes())
        with client() as http:
            result = ingest(doc, args.license, http)
    else:
        from .credentials import load_key
        if not args.broker:
            from .deployment_model import load_topology
            topology, _ = load_topology()
            if "research" not in topology.placement:
                raise ValueError("Place research in harness.toml or specify --broker")
            args.broker = topology.url("research")
        load_key("HARNESS_RESEARCH_KEY", required=False)
        broker = urlsplit(args.broker)
        if broker.scheme not in ("http", "https") or not broker.hostname or broker.username or broker.password or broker.query or broker.fragment:
            raise ValueError("Expected trusted research broker URL")
        key = os.getenv("HARNESS_RESEARCH_KEY") or getpass.getpass("Independent research key: ")
        if len(key) < 16:
            raise ValueError("Research key required")
        field = "query" if args.research_cmd == "search" else "url"
        if field == "query":
            public_query(args.value)
        else:
            public_url(args.value)
        with httpx.Client(timeout=45, trust_env=False, follow_redirects=False,
                          headers={"Authorization": "Bearer " + key}) as http:
            payload = {field: args.value}
            if field == "url" and getattr(args, "pdf", False):
                payload["allow_pdf"] = True
            with http.stream("POST", args.broker.rstrip("/") + "/" + args.research_cmd,
                             json=payload) as response:
                response.raise_for_status()
                raw = bytearray()
                for part in response.iter_bytes():
                    raw.extend(part)
                    if len(raw) > MAX_BODY:
                        raise ValueError("Research response too large")
                result = json.loads(raw)
    print(json.dumps(result, indent=2, ensure_ascii=False))
