import importlib
from fastapi.testclient import TestClient

def test_rest_auth_and_memory(monkeypatch, tmp_path):
    key = "test-key-not-for-production"
    monkeypatch.setenv("HARNESS_API_KEY", key)
    monkeypatch.setenv("MCP_ALLOWED_HOSTS", "nas.example.internal:8001")
    monkeypatch.setenv("MEMORY_DB", str(tmp_path / "memory.db"))
    # This REST/auth test does not exercise a deployed retrieval backend.
    # An isolated local client avoids accidental proxy/remote Qdrant access.
    from qdrant_client import QdrantClient
    from modern_harness import knowledge
    from modern_harness.knowledge import Knowledge
    db = QdrantClient(":memory:")
    monkeypatch.setattr(knowledge, "Knowledge", lambda: Knowledge(db=db))
    service = importlib.reload(importlib.import_module("modern_harness.service"))
    with TestClient(service.app) as client:
        assert client.get("/health").status_code == 200
        assert client.get("/knowledge/info").status_code == 401
        assert client.post("/memory", json={"scope":"test","note":"hello"}).status_code == 401
        headers = {"Authorization": "Bearer " + key}
        assert client.get("/knowledge/info", headers=headers).status_code == 200
        result = client.post("/memory", headers=headers, json={"scope":"test","note":"hello"})
        assert result.status_code == 200
        assert service.memory_search("test", "hello")[0]["note"] == "hello"
        assert client.delete("/memory/" + str(result.json()["id"]), headers=headers).json() == {"deleted":1}
        assert client.post("/mcp", json={}).status_code == 401

        mcp_headers = {
            **headers,
            "Accept": "application/json, text/event-stream",
            "Host": "nas.example.internal:8001",
        }
        init = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "test", "version": "1"},
            },
        }
        assert client.post("/mcp", headers=mcp_headers, json=init).status_code == 200
        assert client.post("/mcp", headers={**mcp_headers, "Host": "untrusted.example"}, json=init).status_code == 421
        assert client.post("/mcp", headers={**mcp_headers, "Origin": "https://untrusted.example"}, json=init).status_code == 403
