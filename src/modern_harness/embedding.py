"""CPU embedding service: standard dense API and private hybrid contract."""
import os
from functools import lru_cache
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
from fastembed import TextEmbedding, SparseTextEmbedding
from .embedding_cache import cache_path, prepare_cache

app = FastAPI()
MODEL = os.getenv("EMBED_MODEL", "intfloat/multilingual-e5-large")
CACHE = str(cache_path(os.getenv("EMBED_CACHE_DIR")))

@lru_cache(maxsize=1)
def model():
    return TextEmbedding(model_name=MODEL, threads=int(os.getenv("EMBED_THREADS", "2")), cache_dir=CACHE, local_files_only=True)

@lru_cache(maxsize=1)
def bm25():
    return SparseTextEmbedding(model_name="Qdrant/bm25", cache_dir=CACHE, local_files_only=True)

class Request(BaseModel):
    model: str
    input: str | list[str]
    query: bool = False

def inputs(request):
    if request.model != MODEL:
        raise HTTPException(400, "Unknown embedding model")
    texts = [request.input] if isinstance(request.input, str) else request.input
    if not 1 <= len(texts) <= 64 or any(not t.strip() or len(t) > 24000 for t in texts):
        raise HTTPException(400, "Invalid input size")
    return texts

@app.get("/health")
def health():
    return {"status": "ok", "model": MODEL}

@app.get("/v1/models")
def models():
    return {"object": "list", "data": [{"id": MODEL, "object": "model", "owned_by": "local"}]}

@app.post("/v1/embeddings")
def embed(request: Request):
    texts = inputs(request)
    return {"object": "list", "model": MODEL, "data": [
        {"object": "embedding", "index": i, "embedding": v.tolist()}
        for i, v in enumerate(model().embed(texts))
    ]}

@app.post("/v1/hybrid-embeddings")
def hybrid(request: Request):
    texts = inputs(request)
    dense = model().query_embed(texts) if request.query else model().passage_embed(texts)
    sparse = bm25().query_embed(texts) if request.query else bm25().passage_embed(texts)
    return {"model": MODEL, "data": [
        {"index": i, "embedding": d.tolist(), "sparse": {"indices": s.indices.tolist(), "values": s.values.tolist()}}
        for i, (d, s) in enumerate(zip(dense, sparse, strict=True))
    ]}


def prepare(model_name, threads, cache_dir=None):
    """Explicit operator installation; runtime handlers stay offline."""
    folder = str(prepare_cache(cache_dir))
    def load(factory, **kwargs):
        try:
            return factory(cache_dir=folder, local_files_only=True, **kwargs)
        except (ValueError, FileNotFoundError):
            return factory(cache_dir=folder, local_files_only=False, **kwargs)
    dense = load(TextEmbedding, model_name=model_name, threads=threads)
    sparse = load(SparseTextEmbedding, model_name="Qdrant/bm25")
    dimension = len(next(iter(dense.query_embed(["model preparation"]))))
    item = next(iter(sparse.query_embed(["model preparation"])))
    if dimension < 1 or len(item.indices) != len(item.values):
        raise RuntimeError("Embedding preparation produced invalid vectors")
    return dimension
