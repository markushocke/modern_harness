import importlib

from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from modern_harness.contracts import Fragment, SourceMetadata
from modern_harness.knowledge import Knowledge

RID = "1" * 36
OTHER = "2" * 36
SOURCE = "/repo/test.cpp"
GOOD = "a" * 64
CHANGED = "b" * 64


def test_candidate_review_scope_and_invalidation(tmp_path, monkeypatch):
    monkeypatch.setenv("HARNESS_API_KEY", "synthetic-key-for-test-only")
    monkeypatch.setenv("HARNESS_REVIEW_KEY", "separate-review-test-only")
    monkeypatch.setenv("MEMORY_DB", str(tmp_path / "memory.db"))
    monkeypatch.setenv("EMBED_DIM", "2")
    def embed(texts, query=False):
        return [{"index": i, "embedding": [1.0, 0.0], "sparse": {"indices": [1], "values": [1.0]}}
                for i, _ in enumerate(texts)]
    knowledge = Knowledge(QdrantClient(":memory:"), embed)
    def replace(digest, repository_id=RID, remove=False):
        metadata = SourceMetadata(repository_id=repository_id, repository_name="repo", repository_root="/repo",
                                  relative_path="test.cpp", digest=digest)
        knowledge.replace(SOURCE, [] if remove else [Fragment(source=SOURCE, text="int example;", line=5)], metadata)
    replace(GOOD)
    service = importlib.reload(importlib.import_module("modern_harness.service"))
    monkeypatch.setattr(service, "Knowledge", lambda: knowledge)
    body = {"repository_id": RID, "kind": "fact", "claim": "Example is declared here.",
            "model": "manual", "evidence": [{"source": SOURCE, "line": 5, "offset": 0, "digest": GOOD}]}
    endpoint = "/learning/candidates"
    headers = {"Authorization": "Bearer synthetic-key-for-test-only"}
    with TestClient(service.app) as http:
        assert http.get(endpoint).status_code == 401
        assert http.post(endpoint, json=body).status_code == 401
        assert http.post(endpoint, headers=headers, json={**body, "repository_id": OTHER}).status_code == 409
        assert http.post(endpoint, headers=headers, json={**body, "evidence": []}).status_code == 422
        assert http.post(endpoint, headers=headers, json={**body, "evidence": [{**body["evidence"][0], "line": 99}]}).status_code == 409
        result = http.post(endpoint, headers=headers, json=body)
        assert result.status_code == 200 and result.json()["status"] == "pending"
        lesson_id = result.json()["id"]
        duplicate = http.post(endpoint, headers=headers, json=body).json()
        assert duplicate == {"id": lesson_id, "status": "pending", "duplicate": True}
        assert http.get(endpoint, headers=headers, params={"repository_id": OTHER}).json()["total"] == 0
        assert http.get(endpoint, headers=headers, params={"repository_id": RID}).json()["items"][0]["status"] == "pending"
        review_path = f"{endpoint}/{lesson_id}/review"
        assert http.post(review_path, json={"decision": "approved"}).status_code == 401
        assert http.post(review_path, headers=headers, json={"decision": "approved"}).status_code == 403
        reviewer = {**headers, "X-Harness-Review-Key": "separate-review-test-only"}
        assert http.post(review_path, headers=reviewer, json={"decision": "approved"}).json()["status"] == "approved"
        assert http.get("/learning/approved", headers=headers, params={"repository_id": RID}).json()["items"][0]["id"] == lesson_id
        replace(CHANGED, OTHER)
        assert http.get(endpoint, headers=headers).json()["items"][0]["status"] == "approved"
        replace(CHANGED)
        assert http.get(endpoint, headers=headers).json()["items"][0]["status"] == "stale"
        assert http.post(review_path, headers=reviewer, json={"decision": "approved"}).status_code == 409
        assert http.get("/learning/approved", headers=headers, params={"repository_id": RID}).json()["items"] == []
        # A stale entry never silently becomes approved again.
        replace(GOOD)
        assert http.get(endpoint, headers=headers).json()["items"][0]["status"] == "stale"
        pending = http.post(endpoint, headers=headers, json=body).json()["id"]
        replace(GOOD, remove=True)
        assert http.post(f"{endpoint}/{pending}/review", headers=reviewer, json={"decision": "approved"}).status_code == 409
        assert http.get(endpoint, headers=headers).json()["items"][0]["status"] == "stale"
