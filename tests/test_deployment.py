import json
from pathlib import Path
from types import SimpleNamespace
import pytest
import yaml

from modern_harness.deployment_model import Topology, load_topology
from modern_harness.deployment_render import render
from modern_harness.deployment_runtime import Controller
from modern_harness.deployment_cli import migrate

pytestmark = pytest.mark.usefixtures("deployment_network")

ROOT = Path(__file__).parents[1]


def topology(name="harness.example.toml"):
    return load_topology(ROOT / "deployments" / name)[0]


def test_single_host_and_split(tmp_path):
    t = topology("harness.single.example.toml")
    assert set(p.host for p in t.placement.values()) == {"local"}
    assert t.url("qdrant", "knowledge") == "http://qdrant:6333"
    assert t.url("routing", "gateway") == "http://gateway:4000"
    assert t.url("inference", "routing") == "http://local.example.internal:8080"
    r = render(t, "local", tmp_path, ROOT)[0]
    assert set(r.compose["services"]) == {"gateway", "intelligence_gateway", "knowledge", "qdrant"}
    assert "ports" not in r.compose["services"]["qdrant"]
    assert t.worker_config("local").manages("strata")
    t = topology()
    r = render(t, "storage", tmp_path / "split", ROOT)[0]
    assert not t.worker_config("storage").manages("strata")
    assert t.worker_config("compute").manages("strata")
    assert t.url("inference", "routing") == "http://compute.example.internal:8080"
    assert "HARNESS_GATEWAY_ADMIN_KEY" not in r.compose["services"]["gateway"]["environment"]
    assert "HARNESS_GATEWAY_ADMIN_KEY" not in r.compose["services"]["knowledge"]["environment"]
    assert r.compose["services"]["intelligence_gateway"]["environment"]["HARNESS_UPSTREAM_URL"] == "http://gateway:4000"
    assert r.compose["services"]["knowledge"]["environment"]["EMBED_URL"] == "http://compute.example.internal:8081/v1"
    config = yaml.safe_load((tmp_path / "split/prometheus.yaml").read_text())
    jobs = {j["job_name"]: j for j in config["scrape_configs"]}
    assert jobs["inference_proxy"]["metrics_path"] == "/metrics/prometheus"
    assert jobs["knowledge"]["static_configs"][0]["targets"] == ["knowledge:8001"]


def test_separated_qdrant_requires_tls(tmp_path):
    t = topology().model_dump(mode="json")
    t["placement"]["qdrant"]["host"] = "compute"
    with pytest.raises(ValueError, match="requires TLS"):
        Topology.model_validate(t)
    cert = tmp_path / "cert.pem"
    cert.write_text("fixture, never sent to real TLS")
    private = tmp_path / "key.pem"
    private.write_text("fixture")
    t["qdrant"] = {"tls_cert": str(cert), "tls_key": str(private)}
    t = Topology.model_validate(t)
    assert t.url("qdrant", "knowledge") == "https://compute.example.internal:6333"
    q = render(t, "compute", tmp_path / "db", ROOT)[0]
    k = render(t, "storage", tmp_path / "knowledge", ROOT)[0]
    assert "QDRANT_API_KEY" in q.required_keys & k.required_keys
    assert q.compose["services"]["qdrant"]["ports"][0]["host_ip"] == "192.168.10.10"


def test_research_is_separate_and_external_grafana(tmp_path):
    data = topology().model_dump(mode="json")
    data["deployment"]["research_egress"] = True
    data["placement"].update(searxng={"host": "storage", "runtime": "external", "url": "https://search.example.internal"},
                             research={"host": "storage"},
                             grafana={"host": "storage", "runtime": "external", "url": "https://grafana.example.internal"})
    t = Topology.model_validate(data)
    core, research = render(t, "storage", tmp_path, ROOT)
    assert research.project != core.project
    assert research.required_keys == {"HARNESS_RESEARCH_KEY"}
    assert set(research.compose["services"]["public-research"]["environment"]) == {"HARNESS_RESEARCH_KEY", "SEARXNG_URL"}
    assert "grafana" not in core.compose["services"]


def test_policy_validation_and_volume(tmp_path):
    data = topology().model_dump(mode="json")
    data["deployment"]["private_network"] = False
    with pytest.raises(ValueError, match="private-network HTTP"):
        Topology.model_validate(data)
    data["deployment"]["private_network"] = True
    data["placement"]["knowledge"]["port"] = 4000
    with pytest.raises(ValueError, match="port collision"):
        Topology.model_validate(data)
    data["placement"]["knowledge"].update(port=8001, existing_volume=True, volume="old_knowledge")
    t = Topology.model_validate(data)
    r = render(t, "storage", tmp_path, ROOT)[0]
    assert r.compose["volumes"]["knowledge"] == {"name": "old_knowledge", "external": True}


def test_runtime_local_no_hidden_install_and_down(tmp_path, monkeypatch):
    calls = []
    def runner(argv, **kwargs):
        calls.append((argv, kwargs))
        return SimpleNamespace(returncode=0, stdout="" if argv[3:5] == ["container", "ls"] else "[]")
    for n in ("HARNESS_API_KEY", "INFERENCE_API_KEY", "HARNESS_GATEWAY_ADMIN_KEY"):
        monkeypatch.setenv(n, n + "-test-value")
    monkeypatch.setenv("DOCKER_HOST", "tcp://forbidden.example.internal:2375")
    monkeypatch.setenv("HARNESS_RESEARCH_KEY", "not-for-core")
    native = SimpleNamespace(down=lambda units: None)
    c = Controller(topology(), "storage", state=tmp_path, runner=runner, native=native)
    with pytest.raises(ValueError, match="apply"):
        c.apply(daily=True)
    assert calls == []
    c.apply(source=ROOT)
    c.apply(daily=True)
    c.down()
    assert all(argv[1:3] == ["--host", "unix:///var/run/docker.sock"] for argv, _ in calls)
    assert all("DOCKER_HOST" not in kw["env"] and "HARNESS_RESEARCH_KEY" not in kw["env"] for _, kw in calls)
    assert any("--pull" in a and "never" in a for a, _ in calls)
    assert not any("-v" in a or "--volumes" in a or "--remove-orphans" in a for a, _ in calls)
    assert not c.manifest.exists()


def test_migration_preserves_data_and_profile(tmp_path):
    path = tmp_path / "worker.toml"
    path.write_text('[server]\nhost="storage.example.internal"\n[inference]\nprofile="saved-model"\nmodel_id="actual-id"\n[agent]\n')
    output = tmp_path / "harness.toml"
    args = SimpleNamespace(legacy=path, output=output, worker_address="compute.example.internal", worker_bind="192.168.10.10",
        server_address="storage.example.internal", server_bind="192.168.10.20", project="oldproject", fresh=False,
        allow_strata_wildcard=True)
    migrate(args)
    t, _ = load_topology(output)
    assert t.inference.profile == "saved-model" and t.inference.allow_wildcard_listener
    assert t.placement["qdrant"].existing_volume
    assert t.volume("qdrant") == "oldproject_qdrant"
    assert output.stat().st_mode & 0o777 == 0o600
    with pytest.raises(FileExistsError):
        migrate(args)
    assert path.is_file()


def test_key_import_selective_and_non_overwriting(tmp_path, monkeypatch):
    from modern_harness import credentials
    monkeypatch.setattr(credentials, "default_config", lambda: tmp_path / "harness.toml")
    env = tmp_path / "legacy.env"
    env.write_text("HARNESS_API_KEY='fixture-key'\nHARNESS_RESEARCH_KEY=do-not-import\n")
    credentials.import_env(env, ["HARNESS_API_KEY"])
    assert (tmp_path / "api.key").read_text() == "fixture-key\n"
    assert not (tmp_path / "research.key").exists()
    with pytest.raises(ValueError, match="already exists"):
        credentials.import_env(env, ["HARNESS_API_KEY"])
    env.write_text("HARNESS_RESEARCH_KEY=$(not-executed)\n")
    with pytest.raises(ValueError, match="literal"):
        credentials.import_env(env, ["HARNESS_RESEARCH_KEY"])
