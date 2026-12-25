"""Persistent hybrid retrieval; one server process owns writes."""
import hashlib
import os
import threading
import uuid
from datetime import datetime, timezone
import httpx
from qdrant_client import QdrantClient, models
from prometheus_client import Counter, Histogram
from .contracts import Fragment, SourceMetadata
from .lexical import symbols

LOCK = threading.RLock()
OPERATIONS = Counter("harness_knowledge_operations_total", "Knowledge operations", ["operation", "outcome"])
LATENCY = Histogram("harness_knowledge_duration_seconds", "Knowledge operation duration", ["operation"])

class Knowledge:
    def __init__(self, db=None, embedder=None):
        connection = {"url": os.getenv("QDRANT_URL", "http://localhost:6333"), "timeout": 60}
        if os.getenv("QDRANT_API_KEY"):
            if not connection["url"].startswith("https://"):
                raise ValueError("Qdrant API key requires HTTPS")
            connection["api_key"] = os.environ["QDRANT_API_KEY"]
        if os.getenv("QDRANT_CA_CERT"):
            connection["verify"] = os.environ["QDRANT_CA_CERT"]
        self.db = db if db is not None else QdrantClient(**connection)
        self.dimension = int(os.getenv("EMBED_DIM", "1024"))
        self.model = os.getenv("EMBED_MODEL", "intfloat/multilingual-e5-large")
        fingerprint = hashlib.sha256(f"{self.model}:{self.dimension}".encode()).hexdigest()[:12]
        self.collection = "knowledge_v2_" + fingerprint
        self.embedder = embedder or self._embed

    def ensure(self):
        with LOCK:
            if not self.db.collection_exists(self.collection):
                self.db.create_collection(
                    self.collection,
                    vectors_config={"dense": models.VectorParams(size=self.dimension, distance=models.Distance.COSINE)},
                    sparse_vectors_config={"bm25": models.SparseVectorParams(modifier=models.Modifier.IDF)},
                )
                for key in ("source", "symbols", "repository_id"):
                    self.db.create_payload_index(self.collection, key, models.PayloadSchemaType.KEYWORD)

    def _embed(self, texts, query=False):
        url = os.environ["EMBED_URL"].rstrip("/") + "/hybrid-embeddings"
        with httpx.Client(timeout=180) as client:
            response = client.post(url, json={"model": self.model, "input": texts, "query": query})
            response.raise_for_status()
            return response.json()["data"]

    def vectors(self, texts, query=False):
        result = self.embedder(texts, query=query)
        if len(result) != len(texts):
            raise ValueError("Embedding response length mismatch")
        vectors = []
        for i, item in enumerate(result):
            if item["index"] != i or len(item["embedding"]) != self.dimension:
                raise ValueError("Embedding index or dimension mismatch")
            vectors.append({"dense": item["embedding"], "bm25": models.SparseVector(**item["sparse"])})
        return vectors

    @staticmethod
    def source_filter(source=None, repository_id=None):
        conditions = []
        if source:
            conditions.append(models.FieldCondition(key="source", match=models.MatchValue(value=source)))
        if repository_id == "legacy":
            conditions.append(models.IsEmptyCondition(is_empty=models.PayloadField(key="repository_id")))
        elif repository_id:
            conditions.append(models.FieldCondition(key="repository_id", match=models.MatchValue(value=repository_id)))
        return models.Filter(must=conditions) if conditions else None

    def replace(self, source: str, fragments: list[Fragment], metadata: SourceMetadata | None = None):
        # Prepare all vectors before modifying storage. Serialized writers/readers
        # prevent in-process observation of partially replaced sources.
        with LATENCY.labels("replace").time(), LOCK:
            try:
                self.ensure()
                points = []
                repo = metadata.repository_id if metadata else "legacy"
                stored = {**metadata.model_dump(), "indexed_at": datetime.now(timezone.utc).isoformat()} if metadata else {}
                for start in range(0, len(fragments), 16):
                    group = fragments[start:start + 16]
                    for f, vector in zip(group, self.vectors([f.text for f in group]), strict=True):
                        if f.source != source:
                            raise ValueError("Source mismatch")
                        payload = {**f.model_dump(), **stored}
                        payload["symbols"] = symbols(f.text)
                        location = f"{source}:{f.line}:{f.offset}"
                        point_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{repo}:{location}" if metadata else location))
                        points.append(models.PointStruct(id=point_id, vector=vector, payload=payload))
                if len({p.id for p in points}) != len(points):
                    raise ValueError("Duplicate fragment locations")
                if points:
                    self.db.upsert(self.collection, points, wait=True)
                self.db.delete(
                    self.collection,
                    models.FilterSelector(filter=models.Filter(
                        must=self.source_filter(source, repo).must,
                        must_not=[models.HasIdCondition(has_id=[p.id for p in points])] if points else [],
                    )),
                    wait=True,
                )
            except Exception:
                OPERATIONS.labels("replace", "error").inc()
                raise
            OPERATIONS.labels("replace", "ok").inc()

    def _search_vector(self, vector, limit, source=None, repository_id=None):
        candidates = max(20, limit * 4)
        filter_ = self.source_filter(source, repository_id)
        prefetch = [models.Prefetch(query=vector["dense"], using="dense", filter=filter_, limit=candidates)]
        if vector["bm25"].indices:
            prefetch.append(models.Prefetch(query=vector["bm25"], using="bm25", filter=filter_, limit=candidates))
        if len(prefetch) == 1:
            result = self.db.query_points(self.collection, query=vector["dense"], using="dense", query_filter=filter_, limit=limit)
        else:
            result = self.db.query_points(self.collection, prefetch=prefetch, query=models.FusionQuery(fusion=models.Fusion.RRF), query_filter=filter_, limit=limit)
        return [{"score": p.score, **self.public_payload(p.payload)} for p in result.points]

    def search(self, query, limit=5, source=None, repository_id=None):
        with LATENCY.labels("search").time(), LOCK:
            try:
                self.ensure()
                vector = self.vectors([query], query=True)[0]
                hits = self._search_vector(vector, limit, source, repository_id)
            except Exception:
                OPERATIONS.labels("search", "error").inc()
                raise
            OPERATIONS.labels("search", "ok").inc()
            return hits

    def search_context(self, query, repository_ids, limit=3):
        """One hybrid query embedding for independent, explicitly scoped ranks."""
        from .contracts import ContextSearch
        scope = ContextSearch(query=query, repository_ids=repository_ids, limit=limit)
        with LATENCY.labels("context_search").time(), LOCK:
            try:
                self.ensure()
                vector = self.vectors([query], query=True)[0]
                groups = [{"repository_id": str(rid), "results": self._search_vector(vector, limit, repository_id=str(rid))}
                          for rid in scope.repository_ids]
            except Exception:
                OPERATIONS.labels("context_search", "error").inc()
                raise
            OPERATIONS.labels("context_search", "ok").inc()
            return {"groups": groups}

    @staticmethod
    def public_payload(payload):
        return {k: v for k, v in (payload or {}).items() if k != "symbols"}

    def search_symbol(self, symbol, limit=10, source=None, repository_id=None):
        with LOCK, LATENCY.labels("symbol").time():
            self.ensure()
            conditions = [models.FieldCondition(key="symbols", match=models.MatchValue(value=symbol))]
            filter_ = self.source_filter(source, repository_id)
            if filter_:
                conditions.extend(filter_.must)
            points, _ = self.db.scroll(self.collection, scroll_filter=models.Filter(must=conditions), limit=limit, with_payload=True, with_vectors=False)
            OPERATIONS.labels("symbol", "ok").inc()
            return [self.public_payload(p.payload) for p in points]


    def _scroll(self, filter_=None, payload=True):
        offset = None
        while True:
            points, offset = self.db.scroll(self.collection, scroll_filter=filter_, limit=256,
                                            offset=offset, with_payload=payload, with_vectors=False)
            yield from points
            if offset is None:
                break

    def inventory(self, repository_id=None):
        """Aggregate current collection metadata without embedding or loading fragment text."""
        with LOCK:
            self.ensure()
            sources = {}
            fields = ["source", "repository_id", "repository_name", "repository_root",
                      "relative_path", "indexed_at", "digest", "public_source"]
            for point in self._scroll(self.source_filter(repository_id=repository_id), fields):
                m = point.payload or {}
                source = m.get("source")
                if not source:
                    continue
                rid = m.get("repository_id") or "legacy"
                item = sources.setdefault((rid, source), {
                    **m, "repository_id": rid, "repository_name": m.get("repository_name", "Legacy / unscoped"),
                    "relative_path": m.get("relative_path", source), "fragments": 0,
                })
                item["fragments"] += 1
            return sorted(sources.values(), key=lambda s: (s["repository_name"], s["relative_path"], s["repository_id"]))

    def inspect_source(self, source, repository_id, offset=0, limit=100):
        """Return persisted fragments in source order (not a live filesystem read)."""
        with LOCK:
            self.ensure()
            rows = [self.public_payload(p.payload) for p in self._scroll(self.source_filter(source, repository_id or "legacy"))]
            rows.sort(key=lambda f: (f["line"], f.get("offset", 0)))
            return {"total": len(rows), "items": rows[offset:offset+limit], "offset": offset}

    def remove_source(self, source, repository_id):
        if not repository_id:
            raise ValueError("Explicit checkout or legacy scope required")
        with LOCK:
            self.ensure()
            filter_ = self.source_filter(source, repository_id)
            count = self.db.count(self.collection, count_filter=filter_, exact=True).count
            self.db.delete(self.collection, models.FilterSelector(filter=filter_), wait=True)
            return {"removed_fragments": count}
