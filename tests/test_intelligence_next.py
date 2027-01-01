import hashlib
import json
import subprocess
from datetime import datetime, timezone

import httpx
import pytest

from modern_harness.code_graph import Graph, import_graph, snapshot
from modern_harness.workspaces import single
from modern_harness.learning_extract import extract
from modern_harness.research import fetch_public, public_url, resolve_public, PublicDocument
from modern_harness.research_cli import ingest
from modern_harness.contracts import PUBLIC_RESEARCH_ID


def test_scip_import_scopes_and_invalidation(tmp_path):
    root = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    for name in ("a.cpp", "b.cpp"):
        (root / name).write_text("int foo;")
    subprocess.run(["git", "-C", str(root), "add", "."], check=True)
    selection = single(root)
    cache = tmp_path / "cache"
    manifest = tmp_path / "snapshot.json"
    manifest.write_text(json.dumps(snapshot(selection, cache=cache)))
    path = tmp_path / "index.json"
    def doc(name, roles):
        return {"relativePath": name,
                "occurrences": [{"symbol": "scip-cpp pkg foo.", "range": [0, 4, 7], "symbolRoles": roles},
                                {"symbol": "local 0", "range": [0, 4, 7], "symbolRoles": 1}],
                "symbols": [{"symbol": "scip-cpp pkg foo.", "relationships": [
                    {"symbol": "scip-cpp pkg bar.", "isImplementation": True}]}]}
    data = {"metadata": {"toolInfo": {"name": "synthetic-scip-fixture", "version": "1"}},
            "documents": [doc("a.cpp", 1), doc("b.cpp", 0)]}
    path.write_text(json.dumps(data))
    assert import_graph(selection, path, manifest, cache=cache)["occurrences"] == 4
    graph = Graph(selection, cache)
    assert graph.status()["status"] == "current"
    assert graph.locations("scip-cpp pkg foo.")[0]["definition"] is True
    assert len(graph.find("local")) == 2
    assert graph.locations("local 0", "b.cpp")[0]["path"] == "b.cpp"
    assert graph.relationships("scip-cpp pkg foo.")[0]["flags"] == "implementation"
    assert graph.context("Inspect `foo`")["items"][0]["locations"]
    data["documents"][1]["relativePath"] = "../outside.cpp"
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        import_graph(selection, path, manifest, cache=cache)
    assert graph.status()["status"] == "current"
    (root / "a.cpp").write_text("int changed;")
    assert graph.status()["status"] == "stale"
    assert graph.context("Inspect `foo`") == {"status": "stale", "items": [], "truncated": False}
    with pytest.raises(ValueError, match="stale"):
        graph.find("foo")


def test_learning_requires_idle_and_valid_evidence(tmp_path):
    class Worker:
        key = "test-key"
        saved = []
        def scope(self):
            return "a" * 36
        def read(self, method, path, **kwargs):
            if path == "/knowledge/search":
                return [{"repository_id": self.scope(), "source": "a.cpp",
                         "line": 1, "offset": 0, "digest": "a"*64, "text": "int foo;"}]
            self.saved.append(kwargs["json"])
            return {"status": "pending"}
    worker = Worker()
    draft = {"kind": "fact", "claim": "foo declared", "evidence": [0]}
    def response(req):
        body = json.loads(req.content)
        assert body["model"] == "coding" and "tools" not in body
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop",
            "message": {"content": json.dumps({"candidates": [draft]})}}]})
    options = dict(transport=httpx.MockTransport(response), cache=tmp_path)
    with pytest.raises(ValueError, match="idle"):
        extract(worker, "http://example.test/v1", "coding", "foo", **options)
    assert len(extract(worker, "http://example.test/v1", "coding", "foo", idle_confirmed=True, **options)["candidates"]) == 1
    assert not worker.saved
    extract(worker, "http://example.test/v1", "coding", "foo", idle_confirmed=True, store=True, **options)
    assert len(worker.saved) == 1
    draft["evidence"] = [5]
    with pytest.raises(ValueError, match="unknown evidence"):
        extract(worker, "http://example.test/v1", "coding", "foo", idle_confirmed=True, store=True, **options)
    assert len(worker.saved) == 1


def test_research_mixed_dns_and_redirect_revalidated():
    for url in ("http://example.org", "https://127.0.0.1", "https://blocked.example.internal",
                "https://example.org:8080", "https://user@example.org", "https://example.org/?token=x"):
        with pytest.raises(ValueError):
            public_url(url)
    def records(*args, **kwargs):
        return [(None, None, None, None, ("93.184.216.34", 443)),
                (None, None, None, None, ("192.168.10.1", 443))]
    with pytest.raises(ValueError):
        resolve_public("example.org", records)
    connections = []
    class Redirect:
        def __init__(self, host, ip, timeout):
            connections.append((host, ip))
        def request(self, *args, **kwargs): pass
        def getresponse(self):
            return self
        status = 302
        def getheader(self, name): return "https://blocked.example.internal/"
        def close(self): pass
    with pytest.raises(ValueError):
        fetch_public("https://example.org", resolver=lambda *a, **k: records()[0:1], connection=Redirect)
    assert connections == [("example.org", "93.184.216.34")]


def test_research_ingress_digest_and_scope():
    content = "Documentation"
    doc = PublicDocument(requested_url="https://example.org/", canonical_url="https://example.org/docs",
        retrieved_at=datetime.now(timezone.utc), content_type="text/plain", raw_sha256="b"*64,
        text_sha256=hashlib.sha256(content.encode()).hexdigest(), text=content)
    def response(req):
        payload = json.loads(req.content)
        assert payload["metadata"]["repository_id"] == PUBLIC_RESEARCH_ID
        assert payload["metadata"]["public_source"]["license_note"] == "operator-reviewed"
        return httpx.Response(200, json={"status": "ok"})
    with httpx.Client(base_url="http://example.test", transport=httpx.MockTransport(response)) as http:
        assert ingest(doc, "operator-reviewed", http)["status"] == "ok"
        doc.text = "tampered"
        with pytest.raises(ValueError, match="digest"):
            ingest(doc, "operator-reviewed", http)


def test_setup_atomic_config_and_dependency_pin(tmp_path, monkeypatch):
    from modern_harness.intelligence_setup import setup, dependency_digest
    from modern_harness.worker_config import WorkerConfig
    from modern_harness.intelligence import validate_navigation
    import tomllib
    root = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    (root / "compile_commands.json").write_text(json.dumps([
        {"directory": str(root), "file": "a.cpp", "arguments": ["clang++", "a.cpp"]}]))
    path = tmp_path / "worker.toml"
    original = '# retain comment\n[server]\nhost = "nas.example.internal"\n[agent]\n'
    path.write_text(original)
    tool = tmp_path / "executable"
    tool.write_text("synthetic tool")
    tool.chmod(0o700)
    monkeypatch.setattr("modern_harness.intelligence_setup.executable", lambda _: str(tool))
    def runner(argv, cwd):
        if "venv" in argv and "--no-managed-python" in argv:
            venv = cwd / "venv"
            template = venv / "lib/python3.12/site-packages/serena/resources"
            template.mkdir(parents=True)
            (template / "serena_config.template.yml").write_text("web_dashboard: false\n")
            (venv / "bin").mkdir()
            (venv / "pyvenv.cfg").touch()
            for exe in ("python", "serena"):
                (venv / "bin" / exe).write_text("synthetic")
                (venv / "bin" / exe).chmod(0o700)
        if "compile" in argv:
            (cwd / "requirements.lock").write_text("synthetic lock")
    options = dict(tools_root=tmp_path / "tools", runner=runner, prepare_project=True)
    selection = single(root)
    cache = tmp_path / "cache"
    result = setup(path, selection, cache, **options)
    assert result["enabled"] and "# retain comment" in path.read_text()
    spec = WorkerConfig.model_validate(tomllib.loads(path.read_text())).intelligence.semantic_navigation
    assert spec.dependency_sha256 == dependency_digest(spec.installation)
    validate_navigation(spec, selection, cache)
    old = path.read_bytes()
    def fail(*args, **kwargs):
        raise RuntimeError("installation failed")
    with pytest.raises(RuntimeError):
        setup(path, selection, cache, **{**options, "runner": fail})
    assert path.read_bytes() == old
    from pathlib import Path
    next(Path(spec.installation).glob("lib/python*/site-packages/serena/resources/serena_config.template.yml")).write_text("tampered")
    with pytest.raises(ValueError, match="digest mismatch"):
        validate_navigation(spec, selection, cache)


def test_refresh_coalesces_across_sessions(tmp_path, monkeypatch):
    from modern_harness.worker_mcp import WorkerKnowledge
    root = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    calls = []
    monkeypatch.setattr(WorkerKnowledge, "index_all", lambda self: calls.append(self.url))
    for _ in range(2):
        worker = WorkerKnowledge(root, "http://example.test", "key", state=tmp_path / "cache" / "index.json", refresh_interval=60)
        worker.refresh_if_due()
    assert len(calls) == 1


def test_research_fetch_text_and_broker_auth(monkeypatch):
    from fastapi.testclient import TestClient
    from modern_harness import research_service
    html = b'<h1>Public title</h1><script>do not extract</script><p>Useful content</p>'
    class Response:
        status = 200
        def __init__(self):
            self.parts = [html, b""]
        def getheader(self, name, default=None):
            return {"Content-Type": "text/html", "Content-Length": str(len(html))}.get(name, default)
        def read1(self, maximum): return self.parts.pop(0)
    class Connection:
        def __init__(self, host, ip, timeout):
            assert host == "example.org" and ip == "93.184.216.34"
        def request(self, method, target, headers):
            assert method == "GET" and headers["Host"] == "example.org"
            assert "Authorization" not in headers
        def getresponse(self): return Response()
        def close(self): pass
    doc = fetch_public("https://example.org", resolver=lambda *a, **k: [(None, None, None, None, ("93.184.216.34", 443))], connection=Connection)
    assert doc.text == "Public title\nUseful content"
    assert doc.raw_sha256 == hashlib.sha256(html).hexdigest()
    monkeypatch.setattr(research_service, "fetch_public", lambda url: doc)
    monkeypatch.setenv("HARNESS_RESEARCH_KEY", "synthetic-broker-test-key")
    with TestClient(research_service.app) as http:
        assert http.post("/fetch", json={"url": "https://example.org"}).status_code == 401
        assert http.post("/fetch", json={"url": "https://example.org"},
                         headers={"Authorization": "Bearer synthetic-broker-test-key"}).json()["text"] == doc.text
