import json
from pathlib import Path
import subprocess
import threading
from contextlib import contextmanager
from types import SimpleNamespace

import httpx
import pytest

from modern_harness.index_progress import Progress
from modern_harness.index_watch import sync_batch
from modern_harness.worker_mcp import WorkerKnowledge
from modern_harness.workspaces import single
from modern_harness.worker_config import WorkerConfig
from modern_harness.worker_agent import merged_config, sandbox_command, start_inside


def checkout(tmp_path):
    root = tmp_path / "app"
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    (root / "a.md").write_text("first")
    (root / "b.md").write_text("second")
    (root / "untracked.md").write_text("excluded")
    subprocess.run(["git", "-C", str(root), "add", "a.md", "b.md"], check=True)
    return single(root)


def test_progress_during_blocked_embedding_and_incremental_reuse(tmp_path):
    selection = checkout(tmp_path)
    entered, release = threading.Event(), threading.Event()
    stored = {}
    calls = []

    def handler(req):
        if req.url.path == "/knowledge/info":
            return httpx.Response(200, json={"collection": "fixture"})
        if req.url.path == "/knowledge/sync-state":
            return httpx.Response(200, json={"collection": "fixture",
                "repository_id": req.url.params["repository_id"], "sources": list(stored.values())})
        data = json.loads(req.content)
        if not calls:
            entered.set()
            assert release.wait(5)
        calls.append(data["source"])
        stored[data["source"]] = {"source": data["source"], "digest": data["metadata"]["digest"],
                                  "fragments": len(data["fragments"]), "consistent": True}
        return httpx.Response(200, json={})

    worker = WorkerKnowledge(selection.cwd, "http://knowledge.example.internal", "fixture",
                             state=tmp_path / "index.json", selection=selection, transport=httpx.MockTransport(handler))
    progress = Progress(selection, worker.url, folder=tmp_path)
    with progress.lock:
        progress.queued()
        t = threading.Thread(target=sync_batch, args=(worker, progress, [selection.primary]))
        t.start()
        try:
            assert entered.wait(5)
            data = worker.index_status()
            assert data["state"] == "indexing"
            assert data["repositories"][selection.primary]["total"] == 2
            assert data["repositories"][selection.primary]["processed"] == 0
            # A caller/UI remains responsive while the source request is blocked.
            assert t.is_alive()
        finally:
            release.set()
            t.join(5)
        assert not t.is_alive()
        data = progress.read()
        assert data["state"] == "ready"
        assert data["repositories"][selection.primary]["processed"] == 2
        sync_batch(worker, progress, [selection.primary])
        assert len(calls) == 2
        assert progress.read()["repositories"][selection.primary]["unchanged"] == 2


def test_progress_interrupted_and_failed(tmp_path):
    selection = checkout(tmp_path)
    progress = Progress(selection, "http://knowledge.example.internal", folder=tmp_path)
    with progress.lock:
        progress.queued()
        assert progress.read()["state"] == "queued"
    assert progress.read()["state"] == "interrupted"
    def fail(**kw):
        raise RuntimeError("secret must not appear")
    with progress.lock:
        progress.queued()
        sync_batch(SimpleNamespace(index=fail), progress, [selection.primary])
        data = progress.read()
        assert data["state"] == "failed"
        assert "secret" not in json.dumps(data)


def test_auto_index_does_not_block_foreground_and_disables_query_refresh(tmp_path, monkeypatch):
    selection = checkout(tmp_path)
    cfg = WorkerConfig.model_validate({"server": {"host": "storage.example.internal"},
                                       "agent": {}, "intelligence": {"auto_index": True,
                                       "watch_files": False, "refresh_interval_seconds": 60}})
    generated = merged_config({}, cfg)
    assert generated["mcp"]["servers"]["harness_knowledge"]["environment"]["HARNESS_REFRESH_INTERVAL"] == "0"
    monkeypatch.setattr("modern_harness.worker_agent.check_ipc", lambda: None)
    monkeypatch.setattr("modern_harness.intelligence.session_settings", lambda: {"auto_index": True, "watch_files": False})
    def forbidden():
        pytest.fail("foreground waited for a synchronous index")
    monkeypatch.setattr("modern_harness.intelligence.refresh_inside", forbidden)
    calls = []
    @contextmanager
    def owned(enabled):
        assert enabled
        calls.append("background-started")
        try:
            yield
        finally:
            calls.append("background-reaped")
    monkeypatch.setattr("modern_harness.index_watch.owned_watcher", owned)
    monkeypatch.setattr("modern_harness.worker_agent.subprocess.call", lambda argv: calls.append("foreground-started") or 0)
    with pytest.raises(SystemExit) as exc:
        start_inside("/fixture/opencode")
    assert exc.value.code == 0
    assert calls == ["background-started", "foreground-started", "background-reaped"]
    monkeypatch.setattr("modern_harness.worker_agent.executable", lambda n: "/fixture/" + n)
    monkeypatch.setattr("modern_harness.worker_agent.managed_cache", lambda: tmp_path / "cache")
    argv = sandbox_command(cfg, selection, tmp_path / "session", canary_path=tmp_path / "canary")
    assert "--allow-cwd" in argv
    from modern_harness.workspaces import Selection, Checkout
    read_only = Selection(selection.primary, (Checkout(selection.primary, selection.cwd, "read"),))
    argv = sandbox_command(cfg, read_only, tmp_path / "session", canary_path=tmp_path / "canary")
    assert "--allow-cwd" not in argv


def test_lan_launcher_does_not_run_blocking_preflight(tmp_path, monkeypatch):
    from unittest.mock import MagicMock
    from modern_harness import worker_agent, opencode_lan
    selection = checkout(tmp_path)
    cfg = WorkerConfig.model_validate({
        "server": {"host": "storage.example.internal"},
        "agent": {"lan": {"bind": "192.168.10.5", "allow_from": "192.168.10.0/24", "allow_http": True}},
        "intelligence": {"auto_index": True}})
    monkeypatch.setattr(worker_agent, "validate_launch", lambda *a: selection)
    monkeypatch.setattr(worker_agent, "global_config", lambda *a: None)
    monkeypatch.setattr(worker_agent, "state_dir", lambda: tmp_path / "state")
    monkeypatch.setattr(worker_agent, "managed_cache", lambda: tmp_path / "cache")
    monkeypatch.setattr(worker_agent, "executable", lambda n: "/fixture/" + n)
    monkeypatch.setenv("HARNESS_API_KEY", "fixture")
    canary = MagicMock()
    canary.__enter__.return_value = canary
    monkeypatch.setattr(worker_agent.socket, "socket", lambda *a: canary)
    monkeypatch.setattr(worker_agent.subprocess, "call", lambda *a, **k: pytest.fail("blocking preflight"))
    calls = []
    def lan_ready(config, command, cwd, env, *, context):
        assert cwd == selection.cwd
        assert command("/fixture/bridge.sock")[-3:] == ["_agent_lan", "/fixture/opencode", "/fixture/bridge.sock"]
        assert json.loads(Path(env["HARNESS_INTELLIGENCE_CONFIG"]).read_text())["auto_index"]
        calls.append("lan")
        return 0
    monkeypatch.setattr(opencode_lan, "run_lan", lan_ready)
    monkeypatch.setattr(opencode_lan, "run_owned", lambda result: result)
    assert worker_agent.launch(cfg, tmp_path / "harness.toml", selection, lan=True) == 0
    assert calls == ["lan"]


def test_background_child_owned_and_interruption_visible(tmp_path, monkeypatch):
    from modern_harness.index_watch import owned_watcher
    selection = checkout(tmp_path)
    url = "http://knowledge.example.internal"
    monkeypatch.chdir(selection.cwd)
    monkeypatch.setenv("HARNESS_WORKSPACE", selection.encode())
    monkeypatch.setenv("HARNESS_URL", url)
    monkeypatch.setenv("HARNESS_CACHE_DIR", str(tmp_path / "cache"))
    exited = threading.Event()
    class Child:
        pid = 123456
        def poll(self):
            return 0 if exited.is_set() else None
        def wait(self, timeout=None):
            assert exited.wait(5)
            return 0
    starts = []
    def spawn(argv, **kwargs):
        starts.append(argv)
        assert kwargs["start_new_session"]
        return Child()
    monkeypatch.setattr("modern_harness.index_watch.subprocess", SimpleNamespace(Popen=spawn, DEVNULL=subprocess.DEVNULL, TimeoutExpired=subprocess.TimeoutExpired))
    monkeypatch.setattr("modern_harness.index_watch.os.killpg", lambda pid, sig: exited.set())
    progress = Progress(selection, url)
    with owned_watcher(True):
        assert progress.read()["state"] == "queued"
        assert not exited.is_set()
    assert exited.is_set()
    assert len(starts) == 1
    assert progress.read()["state"] == "interrupted"


def test_changes_during_initial_pass_are_coalesced(tmp_path, monkeypatch):
    from modern_harness import index_watch
    selection = checkout(tmp_path)
    url = "http://knowledge.example.internal"
    monkeypatch.chdir(selection.cwd)
    monkeypatch.setenv("HARNESS_WORKSPACE", selection.encode())
    monkeypatch.setenv("HARNESS_URL", url)
    monkeypatch.setenv("HARNESS_API_KEY", "fixture")
    monkeypatch.setenv("HARNESS_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("HARNESS_REFRESH_INTERVAL", "0")
    monkeypatch.setattr("modern_harness.intelligence.session_settings", lambda: {"watch_files": True})
    entered, release, followup = threading.Event(), threading.Event(), threading.Event()
    calls = []

    def watch(*roots, **kwargs):
        yield set()  # observer installed before scanning
        assert entered.wait(5)
        yield {(1, str(selection.cwd / "a.md"))}
        yield {(1, str(selection.cwd / "b.md"))}
        release.set()
        assert followup.wait(5)
        raise RuntimeError("fixture observer stops")

    def index(self, *, repository, on_progress):
        calls.append(repository)
        on_progress({"total": 2, "processed": 0, "changed": 0, "unchanged": 0, "removed": 0})
        if len(calls) == 1:
            entered.set()
            assert release.wait(5)
        else:
            followup.set()
        return {"total": 2, "changed": 2, "unchanged": 0, "removed": 0}

    monkeypatch.setattr("watchfiles.watch", watch)
    monkeypatch.setattr(WorkerKnowledge, "index", index)
    progress = Progress(selection, url)
    with progress.lock:
        progress.queued()
        index_watch.run()
    assert calls == [selection.primary, selection.primary]
    result = progress.read()
    assert result["state"] == "ready" and result["watcher"] == "failed"


@pytest.mark.parametrize("lan,mode", [(True, "authorized"), (False, "authorized"),
                                      (True, "veto"), (True, "unscoped"),
                                      (True, "disabled"), (False, "probe")])
def test_launcher_research_timeout_follows_actual_scope(tmp_path, monkeypatch, lan, mode):
    from contextlib import contextmanager
    from unittest.mock import MagicMock
    from modern_harness import worker_agent, opencode_lan, gateway_session

    selection = checkout(tmp_path)
    lifecycle = {"enabled": True}
    if mode != "disabled":
        lifecycle["research"] = {"live": {"allow_model_query_disclosure": True,
            "timeout_seconds": 600, "deep": {"model_aliases": ["coding"]}}}
    if mode == "veto":
        lifecycle["projects"] = [{"root": str(selection.cwd), "allow_live_research": False}]
    cfg = WorkerConfig.model_validate({
        "server": {"host": "storage.example.internal", "intelligence": True},
        "agent": {"lan": {"bind": "192.168.10.5", "allow_from": "192.168.10.0/24", "allow_http": True}},
        "intelligence": {"lifecycle": lifecycle}})
    expected = mode in ("authorized", "probe")
    monkeypatch.setattr(worker_agent, "validate_launch", lambda *a: selection)
    monkeypatch.setattr(worker_agent, "global_config", lambda *a: None)
    monkeypatch.setattr(worker_agent, "state_dir", lambda: tmp_path / "state")
    monkeypatch.setattr(worker_agent, "managed_cache", lambda: tmp_path / "cache")
    monkeypatch.setattr(worker_agent, "executable", lambda n: "/fixture/" + n)
    monkeypatch.setenv("HARNESS_API_KEY", "fixture")
    canary = MagicMock()
    canary.__enter__.return_value = canary
    monkeypatch.setattr(worker_agent.socket, "socket", lambda *a: canary)
    calls = []

    @contextmanager
    def registered(config, selected, cache, *, enabled, checkpoint_id, live_probe, **kwargs):
        live = gateway_session.session_live_policy(config, selected, enabled=enabled,
                    checkpoint=bool(checkpoint_id), live_probe=live_probe)
        assert (live is not None) == expected
        yield "mh-session-" + "x" * 43

    monkeypatch.setattr(gateway_session, "model_session", registered)

    def consume(env):
        generated = json.loads((Path(env["OPENCODE_CONFIG_DIR"]) / "opencode.json").read_text())
        settings = generated["providers"]["harness"]["settings"]
        mcp_env = generated["mcp"]["servers"]["harness_knowledge"]["environment"]
        assert ("headerTimeout" in settings) == expected
        assert ("HARNESS_LIVE_RESEARCH_ENABLED" in env) == expected
        assert ("HARNESS_LIVE_RESEARCH_ENABLED" in mcp_env) == expected
        assert "timeout" not in settings and "chunkTimeout" not in settings
        if expected:
            assert settings["headerTimeout"] == 1_235_000
            assert env["HARNESS_LIVE_RESEARCH_TIMEOUT"] == mcp_env["HARNESS_LIVE_RESEARCH_TIMEOUT"] == "610"
        calls.append("launched")
        return 0

    def lan_ready(config, command, cwd, env, *, context):
        assert command("/fixture/bridge.sock")[-3:] == ["_agent_lan", "/fixture/opencode", "/fixture/bridge.sock"]
        return consume(env)

    monkeypatch.setattr(opencode_lan, "run_lan", lan_ready)
    monkeypatch.setattr(opencode_lan, "run_owned", lambda result: result)
    monkeypatch.setattr(worker_agent.subprocess, "call", lambda *a, **k: consume(k["env"]))
    assert worker_agent.launch(cfg, tmp_path / "harness.toml", selection, lan=lan, check=mode == "probe",
                               checkpoint_id=None if mode == "unscoped" else "test-checkpoint") == 0
    assert calls == ["launched"]
