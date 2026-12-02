"""CPU-only OpenAI-compatible embedding worker."""
import os
from functools import lru_cache
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
from fastembed import TextEmbedding
app = FastAPI()
@lru_cache(maxsize=1)
def model():
    return TextEmbedding(model_name=os.getenv("EMBED_MODEL","BAAI/bge-m3"),threads=int(os.getenv("EMBED_THREADS","2")))
class Request(BaseModel):
    model: str
    input: str | list[str]
@app.get("/health")
def health():
    return {"status":"ok"}
@app.post("/v1/embeddings")
def embed(request: Request):
    texts = [request.input] if isinstance(request.input,str) else request.input
    if not 1 <= len(texts) <= 64 or any(len(t)>24000 for t in texts):
        raise HTTPException(400,"Invalid input size")
    return {"object":"list","model":request.model,"data":[{"object":"embedding","index":i,"embedding":v.tolist()} for i,v in enumerate(model().embed(texts))]}
