import json
from pathlib import Path
import subprocess
from types import SimpleNamespace
import pytest
from modern_harness.worker_config import WorkerConfig, load_config
from modern_harness.worker_agent import merged_config, sandbox_command
from modern_harness.worker_services import Service, Services
from modern_harness.workspaces import Selection, Checkout


def config():
    return WorkerConfig.model_validate({
        "server": {"gateway": "http://nas:4000/v1", "knowledge": "http://nas:8001"},
        "agent": {"context": 65536, "output": 8192},
    })


def test_config_and_generated_provider():
    cfg, _ = load_config(Path(__file__).parents[1] / "deployments/harness.single.example.toml")
    assert cfg.agent.profile == "harness-opencode"
    base = {"mcp": {"servers": {"harness": {"type": "remote"}, "harness_worker": {}, "other": {"type": "local"}}}}
    merged = merged_config(base, cfg)
    assert set(merged["mcp"]["servers"]) == {"harness_knowledge", "other"}
    assert "harness" in base["mcp"]["servers"]  # no mutation
    assert merged["model"] == "harness/coding"
    provider = merged["providers"]["harness"]
    assert provider["settings"]["baseURL"] == cfg.server.gateway
    assert provider["settings"]["apiKey"] == "{env:HARNESS_MODEL_KEY}"
    assert provider["models"]["coding"]["limit"]["context"] == 65536
    with pytest.raises(ValueError):
        merged_config({"provider": {}}, cfg)


def test_config_rejects_bad_urls_and_limits():
    with pytest.raises(ValueError):
        WorkerConfig.model_validate({"server": {"gateway": "http://user:pass@nas:4000/v1", "knowledge": "http://nas:8001"}, "agent": {}})
    with pytest.raises(ValueError):
        WorkerConfig.model_validate({"server": {"gateway": "http://nas:4000/v1", "knowledge": "http://nas:8001"},
                                     "agent": {"context": 1024, "output": 2048}})


@pytest.mark.parametrize("check", [False, True])
def test_nono_argv(monkeypatch, tmp_path, check):
    cfg = config()
    monkeypatch.setattr("modern_harness.worker_agent.executable", lambda name: "/usr/bin/" + name)
    monkeypatch.setattr("modern_harness.worker_agent.managed_cache", lambda: tmp_path / "cache")
    config_dir = tmp_path / "session-config"
    config_dir.mkdir()
    file = tmp_path / "read-only.txt"
    file.write_text("example")
    cfg.agent.read = [str(file)]
    runtime = tmp_path / "runtime"
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(runtime))
    canary = tmp_path / "canary" / "host.sock"
    selection = Selection("repo", (Checkout("repo", tmp_path / "repo", "write"),
                                   Checkout("lib", tmp_path / "lib", "read"),
                                   Checkout("other", tmp_path / "other", "write")))
    args = sandbox_command(cfg, selection, config_dir, canary_path=canary, check=check)
    assert args[:3] == ["/usr/bin/nono", "run", "-vv"]
    assert args[args.index("--profile")+1] == "harness-opencode"
    assert args[args.index("--isolate")+1] == "net,loopback"
    assert args[args.index("--allow-domain")+1] == "nas"
    assert args[args.index("--read")+1] == str(config_dir)
    assert args[args.index("--read-file")+1] == str(file)
    assert str(config_dir / "opencode.json") not in args
    expected_tail = ["_agent_check"] if check else ["_agent_start", "/usr/bin/opencode"]
    assert args[-len(expected_tail):] == expected_tail
    suppressed = [args[i+1] for i, arg in enumerate(args) if arg == "--suppress-save-prompt"]
    assert suppressed == [str(p) for p in (canary, runtime / "bus", runtime / "systemd/private",
                                         Path("/var/run/docker.sock"), runtime / "docker.sock",
                                         runtime / "podman/podman.sock", Path("/run/dbus/system_bus_socket"))]
    assert not any(arg.startswith("--allow-unix-socket") for arg in args)
    assert not set(suppressed).intersection(args[i+1] for i, arg in enumerate(args)
                                             if arg in {"--allow", "--allow-file", "--read", "--read-file"})
    assert "NO_PROXY=localhost,127.0.0.1,::1" in args
    assert {args[i+1] for i, a in enumerate(args) if a == "--allow"} == {str(p) for p in (tmp_path / "repo", tmp_path / "other", tmp_path / "cache")}
    assert str(tmp_path / "lib") in [args[i+1] for i, a in enumerate(args) if a == "--read"]
    assert str(tmp_path) not in args
    assert "HARNESS_API_KEY" not in " ".join(args)


def test_launch_keeps_project_config_and_instructions(monkeypatch, tmp_path):
    from unittest.mock import MagicMock
    from modern_harness import worker_agent

    cfg = config()
    root = tmp_path / "repo"
    root.mkdir()
    project_config = root / "opencode.json"
    project_config.write_text('{"model": "harness/coding", "default_agent": "build"}')
    instructions = root / "AGENTS.md"
    instructions.write_text("Project-specific instructions\n")
    before = {p: p.read_bytes() for p in (project_config, instructions)}
    selection = Selection("repo", (Checkout("repo", root, "write"),))
    monkeypatch.setattr(worker_agent, "validate_launch", lambda *_: selection)
    global_dir = tmp_path / "global"
    global_dir.mkdir()
    (global_dir / "opencode.jsonc").write_text('{// global settings\n"default_agent":"plan"}')
    monkeypatch.setattr(worker_agent, "default_config", lambda: global_dir / "worker.toml")
    monkeypatch.setattr(worker_agent, "executable", lambda name: "/usr/bin/" + name)
    monkeypatch.setattr(worker_agent, "managed_cache", lambda: tmp_path / "cache")
    monkeypatch.setattr(worker_agent, "state_dir", lambda: tmp_path / "state")
    monkeypatch.setenv("HARNESS_API_KEY", "test-key")
    monkeypatch.setenv("OPENCODE_CONFIG", "/unrelated/config.json")
    monkeypatch.setenv("OPENCODE_CONFIG_DIR", "/unrelated/config-dir")
    # This is a launcher unit test; IPC enforcement is covered separately below.
    # It must also run on CI executors that prohibit Unix sockets entirely.
    canary = MagicMock()
    canary.__enter__.return_value = canary
    monkeypatch.setattr(worker_agent.socket, "socket", lambda *_: canary)
    launched = []

    def run(argv, *, cwd, env):
        assert cwd == root
        assert env["HARNESS_WORKSPACE"] == selection.encode()
        session = Path(env["OPENCODE_CONFIG_DIR"])
        launched.append(session)
        assert session.parent == tmp_path / "state"
        assert argv[argv.index("--read")+1] == str(session)
        assert str(session) not in [argv[i+1] for i, arg in enumerate(argv) if arg == "--allow"]
        assert "OPENCODE_CONFIG" not in env
        assert "OPENCODE_DISABLE_PROJECT_CONFIG" not in env
        canary.bind.assert_called_once_with(env["HARNESS_IPC_CANARY"])
        canary.listen.assert_called_once_with(1)
        suppressed = [argv[i+1] for i, arg in enumerate(argv) if arg == "--suppress-save-prompt"]
        assert env["HARNESS_IPC_CANARY"] in suppressed
        generated = session / "opencode.json"
        assert generated.stat().st_mode & 0o777 == 0o600
        data = json.loads(generated.read_text())
        assert data["model"] == "harness/coding"
        assert data["default_agent"] == "plan"
        assert "harness_knowledge" in data["mcp"]["servers"]
        assert "test-key" not in generated.read_text()
        assert not (session / "AGENTS.md").exists()
        assert {p: p.read_bytes() for p in before} == before
        return 0

    monkeypatch.setattr(worker_agent.subprocess, "call", run)
    assert worker_agent.launch(cfg, tmp_path / "worker.toml", root) == 0
    assert len(launched) == 1 and not launched[0].exists()
    assert {p: p.read_bytes() for p in before} == before


def test_global_config_selection(monkeypatch, tmp_path):
    from modern_harness import worker_agent
    cfg = config()
    monkeypatch.setattr(worker_agent, "default_config", lambda: tmp_path / "worker.toml")
    assert worker_agent.global_config(cfg) is None
    jsonc = tmp_path / "opencode.jsonc"
    jsonc.touch()
    assert worker_agent.global_config(cfg) == jsonc
    json_file = tmp_path / "opencode.json"
    json_file.touch()
    with pytest.raises(ValueError, match="Both global"):
        worker_agent.global_config(cfg)
    cfg.agent.config = str(json_file)
    assert worker_agent.global_config(cfg) == json_file


def test_project_config_is_not_a_host_owned_base(monkeypatch, tmp_path):
    from modern_harness import worker_agent

    cfg = config()
    root = tmp_path / "repo"
    root.mkdir()
    cfg.agent.config = str(root / "opencode.json")
    profile = tmp_path / "config/nono/profiles/harness-opencode.json"
    profile.parent.mkdir(parents=True)
    profile.write_text(json.dumps({"extends": "nolabs-ai/opencode", "meta": {},
                                   "linux": {"af_unix_mediation": "pathname"},
                                   "security": {"capability_elevation": False}}))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setattr(worker_agent, "executable", lambda name: "/usr/bin/" + name)
    with pytest.raises(ValueError, match="remove it from harness.toml"):
        worker_agent.validate_launch(cfg, tmp_path / "worker.toml", Selection("repo", (Checkout("repo", root, "write"),)))


class FakeSystemd:
    def __init__(self):
        self.active = set()
        self.stopped = []
        self.failure = None

    def __call__(self, argv, **kwargs):
        if argv[0] == "systemd-run":
            unit = next(a.split("=", 1)[1] for a in argv if a.startswith("--unit="))
            if unit == self.failure:
                raise subprocess.CalledProcessError(1, argv)
            self.active.add(unit)
        elif argv[2] == "is-active":
            status = argv[3] in self.active
            return SimpleNamespace(returncode=0 if status else 3, stdout="active" if status else "inactive", stderr="")
        elif argv[2] == "stop":
            self.active.discard(argv[3])
            self.stopped.append(argv[3])
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    def probe(self, url):
        name = url.split("/")[-1]
        return "modern-harness-" + name + ".service" in self.active


def test_up_idempotent_down_only_owned_and_rollback(tmp_path):
    runner = FakeSystemd()
    services = Services(tmp_path, runner=runner, probe=runner.probe)
    a = Service("strata", ("/bin/strata",), "http://localhost/strata", 1)
    b = Service("embedding", ("/bin/uvicorn",), "http://localhost/embedding", 1)
    runner.failure = b.unit
    with pytest.raises(subprocess.CalledProcessError):
        services.up([a, b])
    assert not runner.active
    assert runner.stopped == [a.unit]
    runner.failure = None
    services.up([a, b])
    services.up([a, b])
    changed = Service("strata", ("/bin/strata", "--changed"), a.health, 1)
    with pytest.raises(RuntimeError, match="different config"):
        services.validate_existing([changed])
    with pytest.raises(RuntimeError, match="different config"):
        services.up([changed])
    assert runner.active == {a.unit, b.unit}
    runner.active.add("modern-harness-node-exporter.service")  # not owned
    services.down()
    assert runner.active == {"modern-harness-node-exporter.service"}


def test_ipc_canary_rejects_reachable_socket(monkeypatch, tmp_path):
    import errno
    from modern_harness.worker_agent import check_ipc

    class Probe:
        deny = False
        connected = []
        def __enter__(self):
            return self
        def __exit__(self, *_):
            pass
        def settimeout(self, _):
            pass
        def connect(self, path):
            self.connected.append(path)
            if self.deny:
                raise PermissionError(errno.EACCES, "denied")

    probe = Probe()
    monkeypatch.setattr("modern_harness.worker_agent.socket.socket", lambda *_: probe)
    monkeypatch.setenv("HARNESS_IPC_CANARY", str(tmp_path / "host.sock"))
    with pytest.raises(RuntimeError, match="connected to host IPC"):
        check_ipc()
    probe.deny = True
    probe.connected.clear()
    check_ipc()
    from modern_harness.worker_agent import privileged_ipc_paths
    assert probe.connected == [str(tmp_path / "host.sock"), *map(str, privileged_ipc_paths())]
    monkeypatch.delenv("HARNESS_IPC_CANARY")
    with pytest.raises(RuntimeError, match="canary missing"):
        check_ipc()


def test_ipc_check_rejects_reachable_privileged_socket(monkeypatch, tmp_path):
    import errno
    from modern_harness.worker_agent import check_ipc, privileged_ipc_paths

    runtime = tmp_path / "runtime"
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(runtime))
    monkeypatch.setenv("HARNESS_IPC_CANARY", str(tmp_path / "host.sock"))

    class Probe:
        def __enter__(self):
            return self
        def __exit__(self, *_):
            pass
        def settimeout(self, _):
            pass
        def connect(self, path):
            if path != str(runtime / "systemd/private"):
                raise PermissionError(errno.EACCES, "denied")

    assert runtime / "systemd/private" in privileged_ipc_paths()
    monkeypatch.setattr("modern_harness.worker_agent.socket.socket", lambda *_: Probe())
    with pytest.raises(RuntimeError, match="unexpectedly permits a privileged UNIX socket"):
        check_ipc()


def test_ipc_canary_real_host_connection_rejected(monkeypatch, tmp_path):
    import socket
    from modern_harness.worker_agent import check_ipc
    try:
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    except PermissionError:
        pytest.skip("Executor does not permit creating Unix sockets")
    with server:
        path = str(tmp_path / "host.sock")
        server.bind(path)
        server.listen(1)
        monkeypatch.setenv("HARNESS_IPC_CANARY", path)
        with pytest.raises(RuntimeError, match="connected to host IPC"):
            check_ipc()


def test_reconcile_changed_units_stops_all_changed_before_start_and_keeps_others(tmp_path):
    runner = FakeSystemd()
    services = Services(tmp_path, runner=runner, probe=runner.probe)
    a = Service("strata", ("/bin/strata",), "http://localhost/strata", 1, revision="old")
    b = Service("embedding", ("/bin/uvicorn",), "http://localhost/embedding", 1)
    c = Service("node-exporter", ("/bin/node",), "http://localhost/node-exporter", 1)
    services.up([a, b, c])
    changed_a = Service("strata", a.argv, a.health, 1, revision="new")
    changed_b = Service("embedding", ("/bin/uvicorn", "--changed"), b.health, 1)
    notices = []
    def notice(rows):
        assert runner.stopped == []
        notices.extend(rows)
    result = services.up([changed_a, changed_b, c], replace_changed=True, before_change=notice)
    assert [r["action"] for r in notices] == ["stop_and_restart", "stop_and_restart", "keep_running"]
    assert runner.stopped == [b.unit, a.unit]
    assert [r["action"] for r in result] == ["restarted", "restarted", "kept_running"]
    assert runner.active == {a.unit, b.unit, c.unit}
    assert services._marker(a.name).read_text() == changed_a.fingerprint
    assert services._marker(b.name).read_text() == changed_b.fingerprint


def test_reconcile_preflight_refuses_unowned_unit_without_stopping_anything(tmp_path):
    runner = FakeSystemd()
    services = Services(tmp_path, runner=runner, probe=runner.probe)
    a = Service("strata", ("/bin/strata",), "http://localhost/strata", 1)
    b = Service("embedding", ("/bin/uvicorn",), "http://localhost/embedding", 1)
    services.up([a])
    runner.active.add(b.unit)
    changed = Service("strata", ("/bin/strata", "--changed"), a.health, 1)
    with pytest.raises(RuntimeError, match="unknown ownership"):
        services.up([changed, b], replace_changed=True)
    assert runner.stopped == [] and runner.active == {a.unit, b.unit}


def test_reconcile_failed_restart_does_not_stop_unchanged_unit(tmp_path):
    runner = FakeSystemd()
    services = Services(tmp_path, runner=runner, probe=runner.probe)
    a = Service("strata", ("/bin/strata",), "http://localhost/strata", 1)
    b = Service("embedding", ("/bin/uvicorn",), "http://localhost/embedding", 1)
    c = Service("node-exporter", ("/bin/node",), "http://localhost/node-exporter", 1)
    services.up([a, b, c])
    runner.failure = b.unit
    changed_a = Service(a.name, ("/bin/strata", "--new"), a.health, 1)
    changed_b = Service(b.name, ("/bin/uvicorn", "--new"), b.health, 1)
    with pytest.raises(subprocess.CalledProcessError):
        services.up([changed_a, changed_b, c], replace_changed=True)
    # Both changed old units were stopped; partially started replacements
    # were rolled back. The unchanged unit remains running and owned.
    assert runner.active == {c.unit}
    assert c.unit not in runner.stopped
    assert not services._marker(a.name).exists() and not services._marker(b.name).exists()
    assert services._marker(c.name).read_text() == c.fingerprint


@pytest.mark.parametrize("mode", ["agent", "lan", "attach", "check", "refresh",
                                  "verification", "graph_build", "memory_index", "browser_capture"])
def test_project_sandbox_grants_do_not_overlap_nono_protected_state(tmp_path, monkeypatch, mode):
    from modern_harness.project_runtime import prepare, use, child_paths, writable_agent_paths
    from modern_harness.tool_telemetry import JOURNAL_ENV
    from uuid import uuid4

    cfg = config()
    monkeypatch.setattr("modern_harness.worker_agent.executable", lambda name: "/usr/bin/" + name)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "host-config"))
    profile = tmp_path / "host-config/nono/profiles/harness-opencode.json"
    profile.parent.mkdir(parents=True)
    profile.write_text("{}")
    project = tmp_path / "project"
    project.mkdir()
    selection = Selection("project", (Checkout("project", project, "write"),))
    runtime = tmp_path / "registry/project-id/generation-1"
    spec = tmp_path / "session-config"
    spec.mkdir()
    options = {
        "agent": {}, "lan": {"lan_socket": tmp_path / "lan.sock"},
        "attach": {"attach_socket": tmp_path / "attach.sock"}, "check": {"check": True},
        "refresh": {"refresh": True}, "verification": {"verification": True},
        "graph_build": {"graph_build": True}, "memory_index": {"memory_index": True},
        "browser_capture": {"browser_capture": (tmp_path / "browser", tmp_path / "pictures")},
    }
    with use(runtime):
        prepare()
        env = child_paths()
        native_roots = [Path(env["HOME"]) / ".nono", Path(env["XDG_STATE_HOME"]) / "nono"]
        # The protected root must be respected even before it exists.
        assert not any(path.exists() for path in native_roots)
        journal = runtime / "agent" / f"tool-events-{uuid4()}.jsonl"
        journal.touch(mode=0o600)
        prior = journal.with_name(f"tool-events-{uuid4()}.jsonl")
        prior.touch(mode=0o600)
        monkeypatch.setenv(JOURNAL_ENV, str(journal))
        monkeypatch.setenv("HARNESS_PROJECT_SESSION_ID", journal.name.removeprefix("tool-events-").removesuffix(".jsonl"))
        argv = sandbox_command(cfg, selection, spec, canary_path=tmp_path / "canary",
                               **options[mode])
        prefix = argv[:argv.index("/usr/bin/nono")]
        assert f"HOME={env['HOME']}" in prefix
        assert f"XDG_STATE_HOME={env['XDG_STATE_HOME']}" in prefix
        grants = {Path(argv[i+1]) for i, flag in enumerate(argv) if flag in ("--allow", "--read")}
        for path in grants:
            assert not any(path.is_relative_to(root) or root.is_relative_to(path) for root in native_roots)
        assert set(writable_agent_paths()) <= grants
        assert all(path.is_dir() for path in writable_agent_paths())
        assert runtime / "agent" not in grants
        assert {Path(argv[i+1]) for i, flag in enumerate(argv) if flag == "--allow-file"} == {journal}
        assert str(prior) not in argv
        files = {Path(argv[i+1]) for i, flag in enumerate(argv) if flag == "--read-file"}
        resolved = Path("/usr/bin/opencode").resolve()
        assert (resolved in files) == (mode in ("agent", "lan", "attach"))
        assert resolved.parent not in grants
        if mode in ("agent", "lan", "attach"):
            assert str(resolved) in argv[argv.index("--")+1:]


def test_project_opencode_grant_uses_resolved_binary_not_installation_tree(tmp_path, monkeypatch):
    from modern_harness.project_runtime import prepare, use

    cfg = config()
    target = tmp_path / "host-install" / "bin" / "opencode"
    target.parent.mkdir(parents=True)
    target.write_text("test-only executable fixture")
    target.chmod(0o700)
    alias = tmp_path / "opencode-link"
    alias.symlink_to(target)
    monkeypatch.setattr("modern_harness.worker_agent.executable",
                        lambda name: "/usr/bin/nono" if name == cfg.agent.nono else str(alias))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "host-config"))
    profile = tmp_path / "host-config/nono/profiles/harness-opencode.json"
    profile.parent.mkdir(parents=True)
    profile.write_text("{}")
    project = tmp_path / "project"
    project.mkdir()
    selection = Selection("project", (Checkout("project", project, "write"),))
    spec = tmp_path / "session-config"
    spec.mkdir()
    with use(tmp_path / "registry/project-id/generation-1"):
        prepare()
        argv = sandbox_command(cfg, selection, spec, canary_path=tmp_path / "canary",
                               lan_socket=tmp_path / "bridge.sock")
    files = {Path(argv[i+1]) for i, flag in enumerate(argv) if flag == "--read-file"}
    recursive = {Path(argv[i+1]) for i, flag in enumerate(argv) if flag in ("--allow", "--read")}
    assert target in files and alias not in files
    assert not any(target.is_relative_to(path) for path in recursive)
    assert argv[-3:] == ["_agent_lan", str(target), str(tmp_path / "bridge.sock")]


def test_project_journal_grant_rejects_external_symlink_and_insecure_files(tmp_path, monkeypatch):
    from modern_harness.project_runtime import prepare, use, tool_journal_path
    from modern_harness.tool_telemetry import JOURNAL_ENV
    from uuid import uuid4

    runtime = tmp_path / "runtime"
    external = tmp_path / "external"
    external.touch(mode=0o600)
    with use(runtime):
        prepare()
        journal = runtime / "agent" / f"tool-events-{uuid4()}.jsonl"
        monkeypatch.delenv(JOURNAL_ENV, raising=False)
        assert tool_journal_path() is None
        monkeypatch.setenv(JOURNAL_ENV, str(external))
        with pytest.raises(ValueError, match="refusing filesystem grant"):
            tool_journal_path()
        monkeypatch.setenv(JOURNAL_ENV, str(journal))
        journal.symlink_to(external)
        with pytest.raises(ValueError, match="refusing filesystem grant"):
            tool_journal_path()
        journal.unlink()
        journal.touch(mode=0o644)
        with pytest.raises(ValueError, match="refusing filesystem grant"):
            tool_journal_path()
        journal.chmod(0o600)
        assert tool_journal_path() == journal
        monkeypatch.setenv("HARNESS_PROJECT_SESSION_ID", str(uuid4()))
        with pytest.raises(ValueError, match="refusing filesystem grant"):
            tool_journal_path()
        monkeypatch.delenv("HARNESS_PROJECT_SESSION_ID")
        journal.unlink()
        journal.hardlink_to(external)
        with pytest.raises(ValueError, match="refusing filesystem grant"):
            tool_journal_path()


def test_project_nono_canary_keeps_native_state_private(tmp_path, monkeypatch):
    from modern_harness.project_runtime import prepare, use, isolation_canary, child_paths

    monkeypatch.setenv("HOME", str(tmp_path / "host"))
    runtime = tmp_path / "registry/project-id/generation-1"
    with use(runtime):
        prepare()
        paths = child_paths()
        roots = [runtime / "agent", Path(paths["HOME"]) / ".nono",
                 Path(paths["XDG_STATE_HOME"]) / "nono"]
        for path in roots:
            path.mkdir(exist_ok=True)
        with isolation_canary() as probes:
            probes = [Path(p) for p in probes]
            assert set(roots) <= {p.parent for p in probes}
            assert all(p.exists() for p in probes)
        assert not any(p.exists() for p in probes)
