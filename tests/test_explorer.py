import importlib
import sqlite3
import uuid
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient
from modern_harness.knowledge import Knowledge
from modern_harness.memory import search_notes, save_note


def embeddings(texts, query=False):
    return [{"index": n, "embedding": [1.,0.,0.],
             "sparse": {"indices": [1], "values": [1.]}} for n, _ in enumerate(texts)]


def test_inventory_legacy_scoped_reads_deletion_and_auth(monkeypatch, tmp_path):
    key = "test-key-not-for-production"
    monkeypatch.setenv("HARNESS_API_KEY", key)
    monkeypatch.setenv("MEMORY_DB", str(tmp_path / "memory.db"))
    monkeypatch.setenv("EMBED_DIM", "3")
    service = importlib.reload(importlib.import_module("modern_harness.service"))
    knowledge = Knowledge(db=QdrantClient(":memory:"), embedder=embeddings)
    monkeypatch.setattr(service, "Knowledge", lambda: knowledge)
    a, b = str(uuid.uuid4()), str(uuid.uuid4())
    source = "/same/file.cpp"
    headers = {"Authorization": "Bearer " + key}
    fragment = {"source": source, "text": "old_symbol <script>untrusted text</script>", "line": 1}
    with TestClient(service.app) as http:
        assert http.get("/explorer").status_code == 200
        assert "frame-ancestors 'none'" in http.get("/explorer").headers["content-security-policy"]
        assert http.get("/explorer/app.js").status_code == 200
        assert http.get("/explorer/style.css").status_code == 200
        for path in ("/knowledge/sources", "/knowledge/statistics", "/memory/search"):
            assert http.get(path).status_code == 401
        assert http.post("/knowledge/inspect", json={"source": source}).status_code == 401
        assert http.post("/knowledge/remove-source", json={"source": source}).status_code == 401
        assert http.put("/knowledge/source", headers=headers, json={"source": source,"fragments":[fragment]}).status_code == 200
        for rid, text in ((a, "specific_a"), (b, "specific_b")):
            metadata = {"repository_id": rid, "repository_name":"checkout", "repository_root":"/same",
                        "relative_path":"file.cpp", "digest":"a"*64}
            body = {"source":source, "metadata":metadata, "fragments":[{**fragment,"text": text}]}
            assert http.put("/knowledge/source", headers=headers, json=body).status_code == 200
            assert http.post("/memory", headers=headers, json={"scope":rid,"note":text}).status_code == 200
        stat = http.get("/knowledge/statistics", headers=headers).json()
        assert (stat["sources"], stat["fragments"], stat["notes"]) == (3,3,2)
        assert len(stat["repositories"]) == 3
        data = http.get("/knowledge/sources", headers=headers, params={"repository_id":a}).json()
        assert data["total"] == 1
        assert data["items"][0]["digest"] == "a"*64
        assert data["items"][0]["indexed_at"]
        result = http.post("/knowledge/inspect",headers=headers,json={"source":source,"repository_id":a}).json()
        assert [f["text"] for f in result["items"]] == ["specific_a"]
        result = http.post("/knowledge/search", headers=headers, json={"query":"anything","repository_id":b}).json()
        assert [f["text"] for f in result] == ["specific_b"]
        scope = {"query": "anything", "repository_ids": [a, b]}
        assert http.post("/knowledge/context-search", json=scope).status_code == 401
        batch = http.post("/knowledge/context-search", headers=headers, json=scope)
        assert batch.status_code == 200
        assert [g["repository_id"] for g in batch.json()["groups"]] == [a, b]
        assert [[hit["text"] for hit in g["results"]] for g in batch.json()["groups"]] == [["specific_a"], ["specific_b"]]
        assert http.post("/knowledge/context-search", headers=headers, json={**scope, "repository_ids": [a, a]}).status_code == 422
        assert http.post("/knowledge/symbol", headers=headers,json={"symbol":"specific_a","repository_id":b}).json() == []
        assert http.get("/memory/search", headers=headers, params={"scope":a}).json()["items"][0]["note"] == "specific_a"
        assert http.post("/knowledge/remove-source", headers=headers, json={"source":source}).status_code == 400
        assert http.post("/knowledge/remove-source", headers=headers, json={"source":source, "repository_id":a}).json() == {"removed_fragments":1}
        stat = http.get("/knowledge/statistics", headers=headers).json()
        assert stat["fragments"] == 2  # legacy and the other checkout survive


def test_legacy_notes_are_preserved(monkeypatch,tmp_path):
    path = tmp_path / "memory.db"
    monkeypatch.setenv("MEMORY_DB", str(path))
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE memory(id INTEGER PRIMARY KEY, scope TEXT NOT NULL, note TEXT NOT NULL)")
        db.execute("INSERT INTO memory(scope,note) VALUES ('/old/path','old note')")
    assert search_notes()["items"][0]["created_at"] is None
    save_note("new-id","new note")
    assert search_notes()["items"][0]["created_at"]
    assert search_notes()["total"] == 2
