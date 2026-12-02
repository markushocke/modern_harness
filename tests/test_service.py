import importlib
from fastapi.testclient import TestClient

def test_rest_auth_and_memory(monkeypatch, tmp_path):
    key = "test-key-not-for-production"
    monkeypatch.setenv("HARNESS_API_KEY", key)
    monkeypatch.setenv("MEMORY_DB", str(tmp_path / "memory.db"))
    service = importlib.import_module("modern_harness.service")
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
