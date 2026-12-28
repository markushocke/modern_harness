from pathlib import Path
from types import SimpleNamespace

import pytest

from modern_harness import deployment_model, network_bind
from modern_harness.deployment_model import Topology, load_topology, resolve_local_bindings
from modern_harness.deployment_render import render
from modern_harness.deployment_runtime import Controller
from modern_harness.deployment_cli import migrate

ROOT = Path(__file__).parents[1]


def topology():
    return load_topology(ROOT / "deployments/harness.example.toml")[0]


def dns(monkeypatch, answers):
    calls = []
    def lookup(name, port, family, kind):
        calls.append(name)
        return [(family, kind, 6, "", (ip, port)) for ip in answers[name]]
    monkeypatch.setattr(network_bind.socket, "getaddrinfo", lookup)
    return calls


def test_dns_defaults_are_pure_and_only_owner_is_resolved(tmp_path, monkeypatch):
    queries = dns(monkeypatch, {"storage.example.internal": ["192.168.10.20"] * 2})
    monkeypatch.setattr(deployment_model, "local_ipv4_addresses", lambda: {"192.168.10.20"})
    t = topology()
    assert t.hosts["storage"].bind is None
    assert t.bind("knowledge") == "storage.example.internal"
    assert t.url("knowledge") == "http://storage.example.internal:8001"
    assert t.url("qdrant", "knowledge") == "http://qdrant:6333"
    assert t.describe()["services"] and t.worker_config("compute", resolve_tools=False)
    assert queries == []
    bindings = resolve_local_bindings(t, "storage")
    assert set(bindings) == {"knowledge", "gateway", "prometheus"}
    assert set(bindings.values()) == {"192.168.10.20"} and queries == ["storage.example.internal"]
    compose = render(t, "storage", tmp_path, ROOT, bindings=bindings)[0].compose
    assert compose["services"]["knowledge"]["ports"][0]["host_ip"] == "192.168.10.20"
    assert "ports" not in compose["services"]["qdrant"]
    assert queries == ["storage.example.internal"]


@pytest.mark.parametrize("answers", [[], ["192.168.10.20", "192.168.10.21"],
                                       ["127.0.1.1"], ["8.8.8.8"], ["0.0.0.0"], ["169.254.1.1"]])
def test_bad_dns_fails_closed(monkeypatch, answers):
    dns(monkeypatch, {"storage.example.internal": answers})
    monkeypatch.setattr(deployment_model, "local_ipv4_addresses", lambda: set(answers))
    with pytest.raises(ValueError):
        resolve_local_bindings(topology(), "storage")


def test_wrong_owner_and_explicit_overrides(monkeypatch):
    queries = dns(monkeypatch, {"storage.example.internal": ["192.168.10.20"],
                               "bind.example.internal": ["192.168.10.21"]})
    monkeypatch.setattr(deployment_model, "local_ipv4_addresses", lambda: {"192.168.10.20", "192.168.10.21", "127.0.0.1"})
    data = topology().model_dump(mode="json")
    data["hosts"]["storage"]["bind"] = "bind.example.internal"
    data["placement"]["knowledge"]["bind"] = "192.168.10.20"
    data["placement"]["phoenix"] = {"host": "storage", "bind": "localhost"}
    t = Topology.model_validate(data)
    assert t.url("knowledge") == "http://storage.example.internal:8001"
    assert t.url("phoenix") == "http://127.0.0.1:6006"
    actual = resolve_local_bindings(t, "storage")
    assert actual["knowledge"] == "192.168.10.20" and actual["gateway"] == "192.168.10.21"
    assert actual["phoenix"] == "127.0.0.1"
    assert queries == ["bind.example.internal"]
    monkeypatch.setattr(deployment_model, "local_ipv4_addresses", lambda: {"192.168.10.20", "127.0.0.1"})
    with pytest.raises(ValueError, match="not assigned"):
        resolve_local_bindings(t, "storage")
    for value in ("0.0.0.0", "8.8.8.8", "::", "192.168.10.999", "a..b"):
        data["hosts"]["storage"]["bind"] = value
        with pytest.raises(ValueError):
            Topology.model_validate(data)


def test_native_projection_uses_pinned_bind_and_health(tmp_path, monkeypatch):
    queries = dns(monkeypatch, {"compute.example.internal": ["192.168.10.10"]})
    monkeypatch.setattr(deployment_model, "local_ipv4_addresses", lambda: {"192.168.10.10"})
    t = topology()
    bindings = resolve_local_bindings(t, "compute")
    assert set(bindings) == {"inference", "embedding", "node", "gpu"}
    cfg = t.worker_config("compute", resolve_tools=False, bindings=bindings)
    assert cfg.inference.url == "http://192.168.10.10:8080"
    assert cfg.embedding.bind == "192.168.10.10" and cfg.embedding.url == "http://192.168.10.10:8081"
    assert "--web.listen-address=192.168.10.10:9100" in cfg.monitoring.node.args
    assert cfg.server.gateway == "http://storage.example.internal:4000/v1"
    assert queries == ["compute.example.internal"]


def test_dns_only_migration_preserves_profile_and_old_file(tmp_path, monkeypatch):
    queries = dns(monkeypatch, {})
    old = tmp_path / "worker.toml"
    old.write_text('[server]\nhost="storage.example.internal"\n[inference]\nprofile="saved"\nmodel_id="actual-id"\n[agent]\n')
    output = tmp_path / "harness.toml"
    migrate(SimpleNamespace(legacy=old, output=output, worker_address="compute.example.internal",
        server_address="storage.example.internal", worker_bind=None, server_bind=None,
        project="oldproject", fresh=False, allow_strata_wildcard=True))
    t, _ = load_topology(output)
    assert all(h.bind is None for h in t.hosts.values())
    assert 'bind =' not in output.read_text()
    assert t.bind("inference") == "compute.example.internal"
    assert t.inference.profile == "saved" and t.volume("qdrant") == "oldproject_qdrant"
    assert old.exists() and not queries


def test_daily_and_targeted_start_refuse_dns_drift_but_shutdown_remains_possible(tmp_path, monkeypatch):
    answers = {"storage.example.internal": ["192.168.10.20"]}
    queries = dns(monkeypatch, answers)
    monkeypatch.setattr(deployment_model, "local_ipv4_addresses", lambda: {"192.168.10.20", "192.168.10.21"})
    for key in ("HARNESS_API_KEY", "INFERENCE_API_KEY", "HARNESS_GATEWAY_ADMIN_KEY"):
        monkeypatch.setenv(key, key + "-fixture")
    calls = []
    def runner(argv, **kwargs):
        calls.append(argv)
        return SimpleNamespace(returncode=0, stdout="")
    c = Controller(topology(), "storage", state=tmp_path, runner=runner, native=SimpleNamespace(down=lambda _: None))
    c.apply(source=ROOT)
    old = c.previous()
    assert old["bindings"]["gateway"] == "192.168.10.20" and queries == ["storage.example.internal"]
    calls.clear()
    answers["storage.example.internal"] = ["192.168.10.21"]
    with pytest.raises(ValueError, match="bind addresses changed"):
        c.apply(daily=True)
    with pytest.raises(ValueError, match="bind addresses changed"):
        c.service_action("start", "knowledge")
    assert not calls and c.previous() == old
    c.apply(source=ROOT)
    updated = c.previous()
    assert updated["bindings"]["gateway"] == "192.168.10.21"
    import yaml
    generated = yaml.safe_load(Path(updated["groups"][0]["file"]).read_text())
    assert generated["services"]["intelligence_gateway"]["ports"][0]["host_ip"] == "192.168.10.21"
    assert not Path(old["groups"][0]["file"]).exists()
    # DNS may be unavailable altogether; stop/down use the saved manifest.
    answers.clear()
    before = len(queries)
    c.service_action("stop", "knowledge", allow_disruption=True)
    c.down()
    assert len(queries) == before and not c.manifest.exists()


def test_interface_enumeration_filters_ipv4(monkeypatch):
    import socket
    import psutil
    monkeypatch.setattr(psutil, "net_if_addrs", lambda: {
        "lo": [SimpleNamespace(family=socket.AF_INET, address="127.0.0.1")],
        "eth": [SimpleNamespace(family=socket.AF_INET, address="192.168.10.20"),
                SimpleNamespace(family=socket.AF_INET6, address="fe80::1")],
    })
    assert network_bind.local_ipv4_addresses() == {"127.0.0.1", "192.168.10.20"}
    network_bind.require_local_ipv4("192.168.10.20")
    with pytest.raises(ValueError, match="not assigned"):
        network_bind.require_local_ipv4("192.168.10.21")


def test_real_local_interface_enumeration():
    try:
        addresses = network_bind.local_ipv4_addresses()
    except ValueError as exc:
        if isinstance(exc.__cause__, PermissionError):
            pytest.skip("Executor denies local network-interface enumeration")
        raise
    assert "127.0.0.1" in addresses
