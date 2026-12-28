import asyncio
import json
import subprocess

import httpx
import pytest

from modern_harness.worker_mcp import WorkerKnowledge, build_mcp, repository_root, TOOLS


def git_repo(path):
    path.mkdir()
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    (path / "status.md").write_text("checkpoint")
    (path / "untracked.md").write_text("not tracked")
    subprocess.run(["git", "-C", str(path), "add", "status.md"], check=True)
    return path


def sync_fixture(requests):
    stored = {}
    def handler(request):
        assert request.headers["Authorization"] == "Bearer test-key"
        if request.url.path == "/knowledge/info":
            return httpx.Response(200, json={"collection": "test"})
        if request.url.path == "/knowledge/sync-state":
            rid = request.url.params["repository_id"]
            return httpx.Response(200, json={"collection": "test", "repository_id": rid,
                                             "sources": list(stored.get(rid, {}).values())})
        body = json.loads(request.content)
        requests.append((request.url.path, body))
        if request.url.path == "/knowledge/source":
            rid = body["metadata"]["repository_id"]
            scope = stored.setdefault(rid, {})
            if body["fragments"]:
                scope[body["source"]] = {"source": body["source"], "digest": body["metadata"]["digest"],
                                         "fragments": len(body["fragments"]), "consistent": True}
            else:
                scope.pop(body["source"], None)
        return httpx.Response(200, json={"id": 7})
    return handler, stored


def test_worker_incremental_and_separate_repositories(tmp_path):
    a = git_repo(tmp_path / "a")
    b = git_repo(tmp_path / "b")
    sub = a / "nested"
    sub.mkdir()
    requests = []

    handler, stored = sync_fixture(requests)
    transport = httpx.MockTransport(handler)
    state = tmp_path / "state.json"
    worker = WorkerKnowledge(sub, "http://nas:8001", "test-key", state=state, transport=transport)
    other = WorkerKnowledge(b, "http://nas:8001", "test-key", state=state, transport=transport)
    assert repository_root(sub) == a
    assert worker.index()["changed"] == 1
    assert requests[0][1]["source"] == str(a / "status.md")
    assert worker.index()["unchanged"] == 1
    assert len(requests) == 1
    assert other.index()["changed"] == 1
    assert len(json.loads(state.read_text())) == 2
    assert worker.index(force=True)["changed"] == 1
    (a / "status.md").write_text("new checkpoint")
    assert worker.index()["changed"] == 1
    (a / "status.md").unlink()
    assert worker.index()["removed"] == 1
    assert requests[-1][1]["fragments"] == []
    assert other.index()["unchanged"] == 1
    scope = worker.repository()["repository_id"]
    assert scope != other.repository()["repository_id"]
    assert worker.remember("approved checkpoint") == {"scope": scope, "id": 7}
    assert requests[-1] == ("/memory", {"scope": scope, "note": "approved checkpoint"})
    assert {tool.name for tool in asyncio.run(build_mcp(worker).list_tools())} == TOOLS


def test_worker_failed_sync_does_not_advance_manifest(tmp_path):
    root = git_repo(tmp_path / "repo")
    state = tmp_path / "state.json"

    def handler(request):
        if request.url.path == "/knowledge/info":
            return httpx.Response(200, json={"collection": "test"})
        return httpx.Response(503)

    worker = WorkerKnowledge(root, "http://nas:8001", "test-key", state=state,
                             transport=httpx.MockTransport(handler))
    with pytest.raises(httpx.HTTPStatusError):
        worker.index()
    assert not state.exists()


def test_worker_requires_git_repository(tmp_path):
    with pytest.raises(ValueError, match="Git repository"):
        repository_root(tmp_path)


def test_unchanged_sources_do_not_reparse_and_renamed_sources_removed(tmp_path, monkeypatch):
    root = git_repo(tmp_path / "repo")
    requests = []
    handler, stored = sync_fixture(requests)
    worker = WorkerKnowledge(root, "http://nas:8001", "test-key", state=tmp_path / "state.json",
                             transport=httpx.MockTransport(handler))
    worker.index()
    def no_parse(*args, **kwargs):
        raise AssertionError("an unchanged file should not be parsed")
    with monkeypatch.context() as m:
        m.setattr("modern_harness.indexer.boundaries", no_parse)
        assert worker.index()["unchanged"] == 1
    subprocess.run(["git", "-C", str(root), "mv", "status.md", "renamed.md"], check=True)
    result = worker.index()
    assert result["changed"] == 1 and result["removed"] == 1
    assert requests[-1][1]["source"].endswith("status.md") and requests[-1][1]["fragments"] == []


def test_task_context_opt_in_and_budget(tmp_path):
    root = git_repo(tmp_path / "repo")
    def handler(request):
        assert request.url.path == "/knowledge/context-search"
        rid = json.loads(request.content)["repository_ids"][0]
        return httpx.Response(200, json={"groups": [{"repository_id": rid, "results": [
            {"repository_id": rid, "source": f"/repo/{i}.cpp", "line": 1, "digest": "a" * 64, "text": "x" * 1400}
            for i in range(3)]}]})
    worker = WorkerKnowledge(root, "http://nas:8001", "test-key", state=tmp_path / "state.json",
                             transport=httpx.MockTransport(handler))
    context = worker.task_context("example", 2000)
    assert context["truncated"] and len(context["items"]) == 1
    assert len(json.dumps(context, ensure_ascii=False)) <= 2000
    assert context["items"][0]["repository_id"] == worker.scope()
    assert {t.name for t in asyncio.run(build_mcp(worker).list_tools())} == TOOLS
    assert {t.name for t in asyncio.run(build_mcp(worker, task_context=True).list_tools())} == TOOLS | {"context_for_task"}


def test_repair_missing_or_partial_server_state(tmp_path):
    root = git_repo(tmp_path / "repo")
    requests = []
    handler, stored = sync_fixture(requests)
    worker = WorkerKnowledge(root, "http://nas:8001", "test-key", state=tmp_path / "state.json",
                             transport=httpx.MockTransport(handler))
    worker.index()
    rid = worker.scope()
    stored[rid].clear()
    assert worker.index()["repaired"] == 1
    stored[rid][str(root / "status.md")]["consistent"] = False
    assert worker.index()["repaired"] == 1
    assert worker.index()["unchanged"] == 1


def test_prepare_task_one_query_with_public_and_reviewed_lessons(tmp_path):
    from modern_harness.contracts import PUBLIC_RESEARCH_ID
    from modern_harness.workspaces import Selection, Checkout
    a = git_repo(tmp_path / "a")
    b = git_repo(tmp_path / "b")
    selection = Selection("a", (Checkout("a", a, "write"), Checkout("b", b, "read")))
    calls = []
    def handler(req):
        calls.append(req.url.path)
        if req.url.path == "/knowledge/context-search":
            ids = json.loads(req.content)["repository_ids"]
            assert len(ids) == 3 and ids[-1] == PUBLIC_RESEARCH_ID
            return httpx.Response(200, json={"groups": [{"repository_id": rid, "results": [
                {"repository_id": rid, "source": "a.cpp", "line": 1, "digest": "a"*64, "text": "Cancellation"}]}
                for rid in ids]})
        assert req.url.path == "/learning/approved" and req.url.params["ranked"] == "true"
        rid = req.url.params["repository_id"]
        return httpx.Response(200, json={"scope": rid, "items": [
            {"repository_id": rid, "id": 1, "claim": "Cancellation rule", "status": "approved"}]})
    worker = WorkerKnowledge(a, "http://nas:8001", "test-key", state=tmp_path / "state.json",
                             transport=httpx.MockTransport(handler), selection=selection)
    result = worker.prepare_context("Cancellation", 12000, learning=True, public_research=True)
    assert calls.count("/knowledge/context-search") == 1
    assert len(result["code"]["items"]) == 2 and len(result["lessons"]) == 3
    assert result["lessons"][-1]["repository_id"] == PUBLIC_RESEARCH_ID
    assert len(result["public_documents"]) == 1


def test_digest_only_manifest_upgrade_avoids_reembedding(tmp_path):
    root = git_repo(tmp_path / "repo")
    requests = []
    handler, stored = sync_fixture(requests)
    state = tmp_path / "state.json"
    worker = WorkerKnowledge(root, "http://nas:8001", "test-key", state=state,
                             transport=httpx.MockTransport(handler))
    worker.index()
    data = json.loads(state.read_text())
    for scope in data.values():
        for path, entry in scope.items():
            scope[path] = entry["digest"]
    state.write_text(json.dumps(data))
    assert worker.index()["unchanged"] == 1
    assert len(requests) == 1
    assert next(iter(next(iter(json.loads(state.read_text()).values())).values()))["fragments"] == 1
