"""Independent, operator-authenticated research service; never import knowledge service."""
import http.client
import hmac
import os
from fastapi import FastAPI, Header, HTTPException, Depends
from pydantic import BaseModel, ConfigDict, Field
import httpx

from .research import fetch_public, search_public

app = FastAPI(title="Modern Harness Public Research")


class SearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str = Field(min_length=1, max_length=200)


class FetchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: str = Field(min_length=1, max_length=2048)


def authorize(authorization: str = Header(default="")):
    secret = os.getenv("HARNESS_RESEARCH_KEY", "")
    if len(secret) < 16:
        raise HTTPException(503, "Research broker not configured")
    if not hmac.compare_digest(authorization, "Bearer " + secret):
        raise HTTPException(401, "Unauthorized")


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/search", dependencies=[Depends(authorize)])
def search(body: SearchRequest):
    try:
        return search_public(os.environ["SEARXNG_URL"], body.query)
    except (ValueError, KeyError, OSError, httpx.HTTPError):
        raise HTTPException(400, "Public search unavailable or denied") from None


@app.post("/fetch", dependencies=[Depends(authorize)])
def fetch(body: FetchRequest):
    try:
        return fetch_public(body.url)
    except (ValueError, OSError, http.client.HTTPException):
        raise HTTPException(400, "Public fetch unavailable or denied") from None

