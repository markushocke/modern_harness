"""Persistent hybrid retrieval; one server process owns writes."""
import hashlib
import os
import threading
import uuid
import httpx
from qdrant_client import QdrantClient, models
from prometheus_client import Counter, Histogram
from .contracts import Fragment
from .lexical import symbols

LOCK = threading.RLock()
OPERATIONS = Counter("harness_knowledge_operations_total", "Knowledge operations", ["operation", "outcome"])
LATENCY = Histogram("harness_knowledge_duration_seconds", "Knowledge operation duration", ["operation"])

class Knowledge:
    def __init__(self, db=None, embedder=None):
        self.db = db if db is not None else QdrantClient(url=os.getenv("QDRANT_URL", "http://localhost:6333"), timeout=60)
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
                for key in ("source", "symbols"):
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
    def source_filter(source):
        return models.Filter(must=[models.FieldCondition(key="source", match=models.MatchValue(value=source))]) if source else None

    def replace(self, source: str, fragments: list[Fragment]):
        # Prepare all vectors before modifying storage. Serialized writers/readers
        # prevent in-process observation of partially replaced sources.
        with LATENCY.labels("replace").time(), LOCK:
            try:
                self.ensure()
                points = []
                for start in range(0, len(fragments), 16):
                    group = fragments[start:start + 16]
                    for f, vector in zip(group, self.vectors([f.text for f in group]), strict=True):
                        if f.source != source:
                            raise ValueError("Source mismatch")
                        payload = f.model_dump()
                        payload["symbols"] = symbols(f.text)
                        point_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{source}:{f.line}:{f.offset}"))
                        points.append(models.PointStruct(id=point_id, vector=vector, payload=payload))
                if len({p.id for p in points}) != len(points):
                    raise ValueError("Duplicate fragment locations")
                if points:
                    self.db.upsert(self.collection, points, wait=True)
                self.db.delete(
                    self.collection,
                    models.FilterSelector(filter=models.Filter(
                        must=[models.FieldCondition(key="source", match=models.MatchValue(value=source))],
                        must_not=[models.HasIdCondition(has_id=[p.id for p in points])] if points else [],
                    )),
                    wait=True,
                )
            except Exception:
                OPERATIONS.labels("replace", "error").inc()
                raise
            OPERATIONS.labels("replace", "ok").inc()

    def search(self, query, limit=5, source=None):
        with LATENCY.labels("search").time(), LOCK:
            try:
                self.ensure()
                vector = self.vectors([query], query=True)[0]
                candidates = max(20, limit * 4)
                filter_ = self.source_filter(source)
                prefetch = [models.Prefetch(query=vector["dense"], using="dense", filter=filter_, limit=candidates)]
                if vector["bm25"].indices:
                    prefetch.append(models.Prefetch(query=vector["bm25"], using="bm25", filter=filter_, limit=candidates))
                if len(prefetch) == 1:
                    result = self.db.query_points(self.collection, query=vector["dense"], using="dense", query_filter=filter_, limit=limit)
                else:
                    result = self.db.query_points(self.collection, prefetch=prefetch, query=models.FusionQuery(fusion=models.Fusion.RRF), query_filter=filter_, limit=limit)
                hits = [{"score": p.score, **self.public_payload(p.payload)} for p in result.points]
            except Exception:
                OPERATIONS.labels("search", "error").inc()
                raise
            OPERATIONS.labels("search", "ok").inc()
            return hits

    @staticmethod
    def public_payload(payload):
        return {k: v for k, v in (payload or {}).items() if k != "symbols"}

    def search_symbol(self, symbol, limit=10, source=None):
        with LOCK, LATENCY.labels("symbol").time():
            self.ensure()
            conditions = [models.FieldCondition(key="symbols", match=models.MatchValue(value=symbol))]
            if source:
                conditions.extend(self.source_filter(source).must)
            points, _ = self.db.scroll(self.collection, scroll_filter=models.Filter(must=conditions), limit=limit, with_payload=True, with_vectors=False)
            OPERATIONS.labels("symbol", "ok").inc()
            return [self.public_payload(p.payload) for p in points]
