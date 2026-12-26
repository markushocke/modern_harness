import json
import subprocess

import httpx
import pytest

from modern_harness.worker_config import WorkerConfig
from modern_harness.workspaces import decode, resolve
from modern_harness.worker_mcp import WorkerKnowledge


def setup(tmp_path):
    for name in ("app", "library", "dependency", "unapproved"):
        subprocess.run(["git", "init", "-q", str(tmp_path / name)], check=True)
    return WorkerConfig.model_validate({
        "server": {"host": "nas.example.internal"}, "agent": {},
        "workspaces": {"platform": {"root": str(tmp_path), "primary": "app",
                                     "write": ["app", "library"], "read": ["dependency"]}},
    })


def test_workspace_selection(tmp_path):
    cfg = setup(tmp_path)
    selection = resolve(cfg, workspace="platform")
    assert selection.cwd == tmp_path / "app"
    assert selection.writable == (tmp_path / "app", tmp_path / "library")
    assert selection.readonly == (tmp_path / "dependency",)
    assert decode(selection.encode(), selection.cwd) == selection
    assert resolve(cfg, workspace="platform", repository="library").cwd == tmp_path / "library"
    assert resolve(cfg, project=tmp_path / "app").writable == (tmp_path / "app",)
    with pytest.raises(ValueError):
        decode(selection.encode(), tmp_path / "unapproved")
    for args in ({"workspace": "other"}, {"workspace": "platform", "repository": "unapproved"},
                 {"workspace": "platform", "project": str(tmp_path / "app")},
                 {"repository": "app"}):
        with pytest.raises(ValueError):
            resolve(cfg, **args)


def test_workspace_refuses_traversal_duplicates_and_symlinks(tmp_path):
    cfg = setup(tmp_path)
    spec = cfg.workspaces["platform"]
    (tmp_path / "alias").symlink_to(tmp_path / "unapproved", target_is_directory=True)
    for invalid in ("../unapproved", "alias", "app"):
        spec.read = [invalid]
        with pytest.raises(ValueError):
            resolve(cfg, workspace="platform")


def test_workspace_knowledge_scope(tmp_path):
    cfg = setup(tmp_path)
    selection = resolve(cfg, workspace="platform")
    requests = []

    def handler(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, json=[{"text": "hit"}])

    worker = WorkerKnowledge(selection.cwd, "http://nas.example.internal:8001", "test-key",
                             state=tmp_path / "index.json", selection=selection,
                             transport=httpx.MockTransport(handler))
    repos = worker.repositories()
    assert [r["name"] for r in repos] == ["app", "library", "dependency"]
    assert [r["access"] for r in repos] == ["write", "write", "read"]
    assert len({r["repository_id"] for r in repos}) == 3
    assert worker.scope() == repos[0]["repository_id"]
    result = worker.search_all("rpc", 2)
    assert [r["repository"] for r in result] == ["app", "library", "dependency"]
    assert [r["repository_id"] for r in requests] == [r["repository_id"] for r in repos]
    assert all(r["limit"] == 2 for r in requests)
    with pytest.raises(ValueError):
        worker.scope(str(tmp_path / "unapproved"))
    with pytest.raises(ValueError):
        worker.search_all("rpc", 31)
