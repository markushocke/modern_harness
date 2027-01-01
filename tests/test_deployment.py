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



def managed_research_data():
    data = topology().model_dump(mode="json")
    data["deployment"]["research_egress"] = True
    data["placement"].update(searxng={"host": "storage"}, research={"host": "storage"})
    return data


def test_managed_searxng_colocated(tmp_path):
    t = Topology.model_validate(managed_research_data())
    core, research = render(t, "storage", tmp_path, ROOT)
    assert t.runtime("searxng") == "compose"
    assert t.url("searxng", "research") == "http://searxng:8080"
    assert not t.published("searxng")
    assert "searxng" not in core.compose["services"]
    search = research.compose["services"]["searxng"]
    broker = research.compose["services"]["public-research"]
    assert "ports" not in search
    assert search["environment"]["SEARXNG_SECRET"] == "${SEARXNG_SECRET:-}"
    assert "SEARXNG_SECRET" not in core.required_keys
    assert research.required_keys == {"HARNESS_RESEARCH_KEY", "SEARXNG_SECRET"}
    assert broker["environment"]["SEARXNG_URL"] == "http://searxng:8080"
    assert "SEARXNG_SECRET" not in broker["environment"]
    assert broker["depends_on"] == {"searxng": {"condition": "service_healthy"}}
    assert search["healthcheck"]["test"][:2] == ["CMD", "/usr/local/searxng/.venv/bin/python"]
    assert "/healthz" in search["healthcheck"]["test"][-1]
    assert research.compose["volumes"]["searxng"] == {"name": "modern_harness_searxng"}
    config = yaml.safe_load((tmp_path / "searxng.yaml").read_text())
    assert config["search"]["formats"] == ["html", "json"]
    assert config["server"] == {"limiter": False, "public_instance": False}
    assert search["volumes"][1]["read_only"]
    assert search["volumes"][1]["target"] == search["environment"]["SEARXNG_SETTINGS_PATH"]


def test_managed_searxng_separate_and_external_compatibility(tmp_path):
    data = managed_research_data()
    data["placement"]["searxng"]["host"] = "compute"
    t = Topology.model_validate(data)
    search, = render(t, "compute", tmp_path / "compute")
    assert search.compose["services"]["searxng"]["ports"] == [
        {"host_ip": "192.168.10.10", "published": "8888", "target": 8080, "protocol": "tcp"}]
    assert search.required_keys == {"SEARXNG_SECRET"}
    _, broker = render(t, "storage", tmp_path / "storage", ROOT)
    assert broker.compose["services"]["public-research"]["environment"]["SEARXNG_URL"] == "http://compute.example.internal:8888"
    assert broker.required_keys == {"HARNESS_RESEARCH_KEY"}
    data["placement"]["searxng"] = {"host": "compute", "url": "https://search.example.internal"}
    t = Topology.model_validate(data)
    assert t.runtime("searxng") == "external"  # previous implicit runtime
    assert render(t, "compute", tmp_path / "external") == []
    assert t.url("searxng", "research") == "https://search.example.internal"


def test_managed_searxng_requires_owned_broker_and_egress():
    data = managed_research_data()
    data["deployment"]["research_egress"] = False
    with pytest.raises(ValueError, match="research_egress"):
        Topology.model_validate(data)
    data["deployment"]["research_egress"] = True
    del data["placement"]["research"]
    with pytest.raises(ValueError, match="requires a managed research broker"):
        Topology.model_validate(data)
    data["placement"]["research"] = {"host": "storage", "runtime": "external", "url": "https://broker.example.internal"}
    with pytest.raises(ValueError, match="requires a managed research broker"):
        Topology.model_validate(data)


def test_managed_searxng_key_scope_and_redeploy(tmp_path, monkeypatch):
    data = managed_research_data()
    data["hosts"]["storage"]["docker_sudo"] = True
    t = Topology.model_validate(data)
    monkeypatch.setenv("HARNESS_API_KEY", "fixture-api")
    monkeypatch.setenv("INFERENCE_API_KEY", "fixture-inference")
    monkeypatch.setenv("HARNESS_GATEWAY_ADMIN_KEY", "fixture-admin")
    monkeypatch.setenv("HARNESS_RESEARCH_KEY", "fixture-research")
    monkeypatch.setenv("SEARXNG_SECRET", "not-used-from-inherited-env")
    calls = []
    def runner(argv, **kwargs):
        calls.append((argv, kwargs["env"]))
        return SimpleNamespace(returncode=0, stdout="")
    c = Controller(t, "storage", state=tmp_path, runner=runner, native=SimpleNamespace(down=lambda units: None))
    c.apply(source=ROOT, install=True)
    keyfile = c.state / "searxng.key"
    secret = keyfile.read_text().strip()
    assert len(secret) == 64 and keyfile.stat().st_mode & 0o777 == 0o600
    assert secret != "not-used-from-inherited-env"
    assert c.previous()["volumes"]["searxng"] == "modern_harness_searxng"
    assert secret not in c.manifest.read_text()
    for argv, env in calls:
        assert secret not in " ".join(argv)
        if "compose" in argv and "modern_harness-research" in argv:
            assert env["SEARXNG_SECRET"] == secret
            assert any(a.startswith("--preserve-env=") and "SEARXNG_SECRET" in a for a in argv)
        else:
            assert "SEARXNG_SECRET" not in env
    first = c.previous()["groups"]
    c.apply(source=ROOT)
    assert c.previous()["groups"] == first
    assert keyfile.read_text().strip() == secret
    calls.clear()
    c.down()
    assert keyfile.read_text().strip() == secret
    assert all("SEARXNG_SECRET" not in env for _, env in calls)
    assert not any("--volumes" in argv or "-v" in argv for argv, _ in calls)


def test_managed_searxng_key_rejects_insecure_file(tmp_path):
    from modern_harness.credentials import generated_key
    keyfile = tmp_path / "searxng.key"
    keyfile.write_text("untrusted-key")
    keyfile.chmod(0o644)
    with pytest.raises(ValueError, match="private regular file"):
        generated_key(tmp_path, "SEARXNG_SECRET")
    assert keyfile.read_text() == "untrusted-key"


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


def test_independent_local_vision_route(tmp_path):
    data=topology().model_dump(mode="json")
    data["vision"]={"alias":"vision","model_id":"vl-local"}
    data["placement"]["vision"]={"host":"compute","runtime":"external","url":"http://192.168.10.10:8090"}
    t=Topology.model_validate(data)
    assert t.coding_aliases()=={"coding":t.inference.model_id}
    assert t.aliases()["vision"]=="vl-local"
    assert "vision" in t.dependencies("routing")
    r=render(t,"storage",tmp_path,ROOT)[0]
    routes={m["model_name"]:m["litellm_params"] for m in yaml.safe_load((tmp_path/"litellm.yaml").read_text())["model_list"]}
    assert routes["vision"]=={"model":"openai/vl-local","api_base":"http://192.168.10.10:8090/v1","api_key":"os.environ/VISION_API_KEY"}
    assert routes["coding"]["api_base"]==t.url("inference","routing")+"/v1"
    assert "VISION_API_KEY" in r.required_keys
    assert "VISION_API_KEY" in r.compose["services"]["gateway"]["environment"]
    assert "VISION_API_KEY" not in r.compose["services"]["intelligence_gateway"]["environment"]
    assert "vision" not in r.compose["services"]
    assert "vision" in r.compose["services"]["intelligence_gateway"]["environment"]["HARNESS_INTELLIGENCE_MODELS"].split(",")
    for invalid_url in ("http://127.0.0.1:8090","https://public.example.internal","https://8.8.8.8:8090",
                        "http://192.168.10.10:8090/proxy"):
        changed={**data,"placement":{**data["placement"],"vision":{**data["placement"]["vision"],"url":invalid_url}}}
        with pytest.raises(ValueError):
            Topology.model_validate(changed)
    with pytest.raises(ValueError,match="distinct"):
        Topology.model_validate({**data,"vision":{"alias":"coding","model_id":"vl-local"}})
    with pytest.raises(ValueError,match="both"):
        Topology.model_validate({**data,"vision":None})
    with pytest.raises(ValueError):
        Topology.model_validate({**data,"deployment":{**data["deployment"],"private_network":False}})


def test_prometheus_actual_target_health_is_not_service_readiness():
    import httpx
    from modern_harness.deployment_runtime import prometheus_scrapes,METRICS
    t=topology()
    targets=[{"scrapePool":{"inference":"inference_proxy","gateway":"intelligence_gateway"}.get(name,name),
              "health":"up","scrapeUrl":t.url(name,"prometheus")+(t.inference.metrics_path if name=="inference" else path)}
             for name,path in METRICS.items() if name in t.placement]
    def handler(req):
        assert req.url.path=="/api/v1/targets"
        return httpx.Response(200,json={"status":"success","data":{"activeTargets":targets}})
    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        assert prometheus_scrapes(http,t)["status"]=="passed"
        targets[0]["health"]="down"
        assert prometheus_scrapes(http,t)["status"]=="incomplete"
        targets[0]["health"]="up"
        targets[0]["scrapeUrl"]="http://other.example.internal/metrics"
        assert "target_mismatch" in prometheus_scrapes(http,t)["jobs"].values()
        targets.clear()
        assert set(prometheus_scrapes(http,t)["jobs"].values())=={"missing"}
