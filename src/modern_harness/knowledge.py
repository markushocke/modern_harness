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
from .context_policy import explicit_symbols
from .contracts import PUBLIC_RESEARCH_ID
from .source_transactions import SourceJournal, generation_filter, invisible

LOCK = threading.RLock()
OPERATIONS = Counter("harness_knowledge_operations_total", "Knowledge operations", ["operation", "outcome"])
LATENCY = Histogram("harness_knowledge_duration_seconds", "Knowledge operation duration", ["operation"])

class Knowledge:
    def __init__(self, db=None, embedder=None, *, journal_path=None):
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
        from .project_namespace import collection_name
        self.collection = collection_name(fingerprint)
        self.embedder = embedder or self._embed
        self.journal = SourceJournal(journal_path, ephemeral=(db is not None and journal_path is None
                                                                  and not os.getenv("MEMORY_DB")))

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
        with httpx.Client(timeout=180, trust_env=False, follow_redirects=False) as client:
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

    def visible_filter(self, source=None, repository_id=None):
        base = self.source_filter(source, repository_id)
        hidden = [invisible(self.source_filter, repo, name, generation, phase)
                  for repo, name, generation, phase in self.journal.rows(self.collection, repository_id, source)]
        return models.Filter(must=base.must if base else [], must_not=hidden) if hidden else base

    def recover(self, repository=None, source=None):
        """Remove only the invisible generation; journal deletion follows acknowledged cleanup."""
        for repo, name, generation, phase in self.journal.rows(self.collection, repository, source):
            self.db.delete(self.collection, models.FilterSelector(
                filter=invisible(self.source_filter, repo, name, generation, phase)), wait=True)
            self.journal.forget(self.collection, repo, name, generation)

    def replace(self, source: str, fragments: list[Fragment], metadata: SourceMetadata | None = None):
        # Prepare all vectors before modifying storage. Serialized writers/readers
        # prevent in-process observation of partially replaced sources.
        with LATENCY.labels("replace").time(), LOCK:
            try:
                self.ensure()
                points = []
                repo = metadata.repository_id if metadata else "legacy"
                self.recover(repo, source)
                generation = uuid.uuid4().hex
                stored = {**metadata.model_dump(), "indexed_at": datetime.now(timezone.utc).isoformat()} if metadata else {}
                for start in range(0, len(fragments), 16):
                    group = fragments[start:start + 16]
                    for f, vector in zip(group, self.vectors([f.text for f in group]), strict=True):
                        if f.source != source:
                            raise ValueError("Source mismatch")
                        payload = {**f.model_dump(), **stored, "expected_fragments": len(fragments), "_generation": generation}
                        payload["symbols"] = symbols(f.text)
                        location = f"{source}:{f.line}:{f.offset}"
                        point_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{repo}:{location}:{generation}"))
                        points.append(models.PointStruct(id=point_id, vector=vector, payload=payload))
                if len({p.id for p in points}) != len(points):
                    raise ValueError("Duplicate fragment locations")
                # Persist the exclusion before the first Qdrant mutation.
                self.journal.begin(self.collection, repo, source, generation)
                for start in range(0, len(points), 128):
                    self.db.upsert(self.collection, points[start:start+128], wait=True)
                stage = models.Filter(must=[*self.source_filter(source, repo).must, generation_filter(generation)])
                if self.db.count(self.collection, count_filter=stage, exact=True).count != len(points):
                    raise RuntimeError("Incomplete staged source")
                # This SQLite transaction is the sole visibility switch.
                self.journal.commit(self.collection, repo, source, generation)
                self.recover(repo, source)
            except Exception:
                OPERATIONS.labels("replace", "error").inc()
                raise
            OPERATIONS.labels("replace", "ok").inc()

    def _search_vector(self, vector, limit, source=None, repository_id=None):
        candidates = max(20, limit * 4)
        filter_ = self.visible_filter(source, repository_id)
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
                exact = explicit_symbols(query)
                groups = []
                for rid in map(str, scope.repository_ids):
                    hits = self._search_vector(vector, limit, repository_id=rid)
                    # Explicit C++ qualified/backtick identifiers get a bounded
                    # lexical retrieval lane. Not semantic compiler resolution.
                    if exact and rid != PUBLIC_RESEARCH_ID:
                        lexical = []
                        for symbol in exact:
                            lexical.extend(self.search_symbol(symbol, limit=2, repository_id=rid))
                        seen = set()
                        ordered = []
                        # Reserve room for hybrid evidence; a symbol mention
                        # alone is not proof of relevance or a definition.
                        for row in lexical[:max(1, limit // 2)] + hits + lexical:
                            key = (row.get("source"), row.get("line"), row.get("offset", 0))
                            if key not in seen:
                                seen.add(key)
                                ordered.append(row)
                        hits = ordered[:limit]
                    groups.append({"repository_id": rid, "results": hits})

            except Exception:
                OPERATIONS.labels("context_search", "error").inc()
                raise
            OPERATIONS.labels("context_search", "ok").inc()
            return {"groups": groups}

    @staticmethod
    def public_payload(payload):
        return {k: v for k, v in (payload or {}).items() if k not in ("symbols", "_generation")}

    def search_symbol(self, symbol, limit=10, source=None, repository_id=None):
        with LOCK, LATENCY.labels("symbol").time():
            self.ensure()
            conditions = [models.FieldCondition(key="symbols", match=models.MatchValue(value=symbol))]
            filter_ = self.visible_filter(source, repository_id)
            if filter_:
                conditions.append(filter_)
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
            for point in self._scroll(self.visible_filter(repository_id=repository_id), fields):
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

    def sync_state(self, repository_id):
        """Compact scoped fingerprints, without loading source content or embedding."""
        with LOCK:
            self.ensure()
            self.recover(repository_id)
            sources = {}
            for point in self._scroll(self.visible_filter(repository_id=repository_id),
                                      ["source", "digest", "expected_fragments"]):
                payload = point.payload or {}
                source = payload.get("source")
                if not source:
                    continue
                count = payload.get("expected_fragments")
                row = sources.setdefault(source, {"source": source, "digest": payload.get("digest"),
                                                   "fragments": 0, "expected": count, "consistent": True})
                row["fragments"] += 1
                row["consistent"] &= row["digest"] == payload.get("digest") and row["expected"] == count
                if len(sources) > 50_000:
                    raise ValueError("Scope exceeds synchronization catalogue limit")
            for row in sources.values():
                row["consistent"] &= row["expected"] is None or row["expected"] == row["fragments"]
            return {"collection": self.collection, "repository_id": repository_id, "sources": list(sources.values())}

    def inspect_source(self, source, repository_id, offset=0, limit=100):
        """Return persisted fragments in source order (not a live filesystem read)."""
        with LOCK:
            self.ensure()
            rows = [self.public_payload(p.payload) for p in self._scroll(self.visible_filter(source, repository_id or "legacy"))]
            rows.sort(key=lambda f: (f["line"], f.get("offset", 0)))
            return {"total": len(rows), "items": rows[offset:offset+limit], "offset": offset}

    def remove_source(self, source, repository_id):
        if not repository_id:
            raise ValueError("Explicit checkout or legacy scope required")
        with LOCK:
            self.ensure()
            filter_ = self.visible_filter(source, repository_id)
            count = self.db.count(self.collection, count_filter=filter_, exact=True).count
            # Scope metadata is not needed for a delete; select the explicit
            # repository without fabricating source metadata.
            self.recover(repository_id, source)
            generation = uuid.uuid4().hex
            self.journal.begin(self.collection, repository_id, source, generation)
            self.journal.commit(self.collection, repository_id, source, generation)
            self.recover(repository_id, source)
            return {"removed_fragments": count}
