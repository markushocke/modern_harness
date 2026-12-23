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


def test_worker_incremental_and_separate_repositories(tmp_path):
    a = git_repo(tmp_path / "a")
    b = git_repo(tmp_path / "b")
    sub = a / "nested"
    sub.mkdir()
    requests = []

    def handler(request):
        assert request.headers["Authorization"] == "Bearer test-key"
        if request.url.path == "/knowledge/info":
            return httpx.Response(200, json={"collection": "test"})
        body = json.loads(request.content)
        requests.append((request.url.path, body))
        return httpx.Response(200, json={"id": 7})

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
