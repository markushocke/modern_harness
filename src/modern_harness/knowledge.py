import os
import uuid
import httpx
from qdrant_client import QdrantClient, models
from .contracts import Fragment

class Knowledge:
    def __init__(self):
        self.db = QdrantClient(url=os.getenv("QDRANT_URL", "http://localhost:6333"))
        self.dimension = int(os.getenv("EMBED_DIM", "1024"))
        self.collection = "knowledge_v1"
    def ensure(self):
        if not self.db.collection_exists(self.collection):
            self.db.create_collection(self.collection, vectors_config=models.VectorParams(size=self.dimension, distance=models.Distance.COSINE))
    def embed(self, text):
        url = os.environ["EMBED_URL"].rstrip("/") + "/embeddings"
        with httpx.Client(timeout=120) as client:
            response = client.post(url, json={"model":os.environ["EMBED_MODEL"],"input":text})
            response.raise_for_status()
            vector = response.json()["data"][0]["embedding"]
        if len(vector) != self.dimension:
            raise ValueError("Embedding dimension mismatch")
        return vector
    def replace(self, source: str, fragments: list[Fragment]):
        self.ensure()
        points = [models.PointStruct(id=str(uuid.uuid5(uuid.NAMESPACE_URL, f"{source}:{f.line}")), vector=self.embed(f.text), payload=f.model_dump()) for f in fragments]
        if points:
            self.db.upsert(self.collection, points, wait=True)
        self.db.delete(self.collection, models.FilterSelector(filter=models.Filter(must=[models.FieldCondition(key="source",match=models.MatchValue(value=source))],must_not=[models.HasIdCondition(has_id=[p.id for p in points])] if points else [])), wait=True)
    def search(self, query, limit=5):
        self.ensure()
        return [{"score":p.score, **(p.payload or {})} for p in self.db.query_points(self.collection, query=self.embed(query), limit=limit).points]
