import json
from pathlib import Path
import subprocess
from types import SimpleNamespace
import pytest
from modern_harness.worker_config import WorkerConfig, load_config
from modern_harness.worker_agent import merged_config, sandbox_command
from modern_harness.worker_services import Service, Services


def config():
    return WorkerConfig.model_validate({
        "server": {"gateway": "http://nas:4000/v1", "knowledge": "http://nas:8001"},
        "agent": {"context": 65536, "output": 8192},
    })


def test_config_and_generated_provider():
    cfg, _ = load_config(Path(__file__).parents[1] / "deployments/worker/worker.example.toml")
    assert cfg.agent.profile == "harness-opencode"
    base = {"mcp": {"servers": {"harness": {"type": "remote"}, "harness_worker": {}, "other": {"type": "local"}}}}
    merged = merged_config(base, cfg)
    assert set(merged["mcp"]["servers"]) == {"harness_knowledge", "other"}
    assert "harness" in base["mcp"]["servers"]  # no mutation
    assert merged["model"] == "harness/coding"
    provider = merged["providers"]["harness"]
    assert provider["settings"]["baseURL"] == cfg.server.gateway
    assert provider["settings"]["apiKey"] == "{env:HARNESS_API_KEY}"
    assert provider["models"]["coding"]["limit"]["context"] == 65536
    with pytest.raises(ValueError):
        merged_config({"provider": {}}, cfg)


def test_config_rejects_bad_urls_and_limits():
    with pytest.raises(ValueError):
        WorkerConfig.model_validate({"server": {"gateway": "http://user:pass@nas:4000/v1", "knowledge": "http://nas:8001"}, "agent": {}})
    with pytest.raises(ValueError):
        WorkerConfig.model_validate({"server": {"gateway": "http://nas:4000/v1", "knowledge": "http://nas:8001"},
                                     "agent": {"context": 1024, "output": 2048}})


def test_nono_argv(monkeypatch, tmp_path):
    cfg = config()
    monkeypatch.setattr("modern_harness.worker_agent.executable", lambda name: "/usr/bin/" + name)
    monkeypatch.setattr("modern_harness.worker_agent.managed_cache", lambda: tmp_path / "cache")
    args = sandbox_command(cfg, tmp_path / "repo", tmp_path / "opencode.json")
    assert args[:3] == ["/usr/bin/nono", "run", "-vv"]
    assert args[args.index("--profile")+1] == "harness-opencode"
    assert args[args.index("--isolate")+1] == "net,loopback"
    assert args[args.index("--allow-domain")+1] == "nas"
    assert args[-2:] == ["_agent_start", "/usr/bin/opencode"]
    assert "NO_PROXY=localhost,127.0.0.1,::1" in args
    assert str(tmp_path / "repo") in args
    assert "HARNESS_API_KEY" not in " ".join(args)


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
        def __enter__(self):
            return self
        def __exit__(self, *_):
            pass
        def settimeout(self, _):
            pass
        def connect(self, _):
            if self.deny:
                raise PermissionError(errno.EACCES, "denied")

    probe = Probe()
    monkeypatch.setattr("modern_harness.worker_agent.socket.socket", lambda *_: probe)
    monkeypatch.setenv("HARNESS_IPC_CANARY", str(tmp_path / "host.sock"))
    with pytest.raises(RuntimeError, match="connected to host IPC"):
        check_ipc()
    probe.deny = True
    check_ipc()
    monkeypatch.delenv("HARNESS_IPC_CANARY")
    with pytest.raises(RuntimeError, match="canary missing"):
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
