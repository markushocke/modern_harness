import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from modern_harness.deployment_model import Topology, load_topology
from modern_harness.deployment_render import render
from modern_harness.deployment_runtime import Controller
from modern_harness.worker_services import Service

pytestmark = pytest.mark.usefixtures("deployment_network")

ROOT = Path(__file__).parents[1]
QDRANT = "a" * 64
GRAFANA = "b" * 64
ORPHAN = "c" * 64
ONEOFF = "d" * 64


def topology():
    return load_topology(ROOT / "deployments/harness.example.toml")[0]


class Docker:
    def __init__(self):
        self.calls = []
        self.rows = {}
        self.mounts = {}
        self.states = {}

    def add(self, ident, service, *, project="modern_harness", state="running", oneoff=False, mounts=()):
        self.rows[ident] = (project, service, state, oneoff)
        self.mounts[ident] = list(mounts)

    def __call__(self, argv, **kwargs):
        self.calls.append(argv)
        if argv[0] == "ss":
            return SimpleNamespace(returncode=0, stdout="LISTEN 0 128 0.0.0.0:8080 0.0.0.0:*\n")
        assert argv[:3] == ["docker", "--host", "unix:///var/run/docker.sock"]
        assert "DOCKER_HOST" not in kwargs["env"]
        args = argv[3:]
        if args[:2] == ["container", "ls"]:
            project = args[args.index("--filter") + 1].split("=", 2)[2]
            output = "\n".join(f"{i}\tlegacy-{s}\t{s}\t{state}\t{str(oneoff).lower()}"
                               for i, (p, s, state, oneoff) in self.rows.items() if p == project)
        elif args[:2] == ["container", "inspect"]:
            assert args[3] == "{{json .Mounts}}"
            output = json.dumps(self.mounts[args[-1]])
        elif "ps" in args:
            output = json.dumps(self.states.get(args[-1], []))
        else:
            output = ""
        return SimpleNamespace(returncode=0, stdout=output)

    def mutations(self):
        return [a for a in self.calls if a[3:5] == ["container", "stop"] or
                (a[3:4] == ["compose"] and any(n in a[4:] for n in ("up", "stop", "down", "build", "pull")))]


class Native:
    def __init__(self):
        self.active = set()
        self.managed = set()
        self.calls = []

    def status(self, names):
        return [{"unit": "modern-harness-" + n + ".service", "managed": n in self.managed,
                 "active": n in self.active} for n in names]

    def validate_existing(self, services):
        assert all(s.name not in self.active or s.name in self.managed for s in services)

    def down(self, names):
        self.calls.append(("down", list(names)))
        self.active.difference_update(names)
        self.managed.difference_update(names)

    def up(self, services):
        names = [s.name for s in services]
        self.calls.append(("up", names))
        self.active.update(names)
        self.managed.update(names)
        return []


@pytest.fixture
def keys(monkeypatch):
    for n in ("HARNESS_API_KEY", "INFERENCE_API_KEY", "HARNESS_GATEWAY_ADMIN_KEY", "GRAFANA_PASSWORD"):
        monkeypatch.setenv(n, n + "-fixture")
    monkeypatch.setenv("DOCKER_HOST", "tcp://forbidden.example.internal:2375")


def controller(tmp_path, docker, native=None, t=None, host="storage"):
    c = Controller(t or topology(), host, state=tmp_path, runner=docker, native=native or Native())
    c.native_plan = lambda units=None, *, bindings=None: [Service(n, ("/bin/fixture",), "http://localhost/health", 1)
                                       for n in (c.units if units is None else units)]
    return c


def test_grafana_managed_external_omitted(tmp_path):
    data = topology().model_dump(mode="json")
    assert "grafana" not in data["placement"]
    data["placement"]["grafana"] = {"host": "storage"}
    t = Topology.model_validate(data)
    r = render(t, "storage", tmp_path, ROOT)[0]
    assert "grafana" in r.compose["services"]
    assert "GRAFANA_PASSWORD" in r.required_keys
    assert r.compose["volumes"]["grafana"]["name"] == "modern_harness_grafana"
    data["placement"]["grafana"].update(runtime="external", url="https://grafana.example.internal")
    t = Topology.model_validate(data)
    r = render(t, "storage", tmp_path / "external", ROOT)[0]
    assert "grafana" not in r.compose["services"] and "GRAFANA_PASSWORD" not in r.required_keys


def test_adopt_explicit_and_preserve_existing_data(tmp_path, keys):
    d = Docker()
    d.add(QDRANT, "qdrant", mounts=[{"Type": "volume", "Name": "wrong", "Destination": "/qdrant/storage"}])
    d.add(ORPHAN, "old-proxy")
    d.add(ONEOFF, "knowledge", oneoff=True)
    c = controller(tmp_path, d)
    plan = c.migration_plan()
    assert not c.manifest.exists() and not d.mutations()
    by_id = {r["id"]: r for r in plan["compose"]}
    assert by_id[QDRANT]["disposition"] == "adoption_candidate" and not by_id[QDRANT]["volume_matches"]
    assert by_id[ORPHAN]["disposition"].startswith("unplaced")
    assert by_id[ONEOFF]["disposition"].startswith("unplaced")
    with pytest.raises(ValueError, match="data mount"):
        c.apply(source=ROOT, adopt_existing=True)
    d.mounts[QDRANT][0]["Name"] = "modern_harness_qdrant"
    with pytest.raises(ValueError, match="explicit adoption"):
        c.apply(source=ROOT)
    assert not c.manifest.exists() and not d.mutations()
    c.apply(source=ROOT, adopt_existing=True)
    assert c.manifest.exists()
    assert not any("stop" in a or "--remove-orphans" in a or "-v" in a for a in d.mutations())
    c.apply(source=ROOT)  # later normal operation needs no repeated adoption
    assert len(c.migration_plan()["compose"]) == 3
    with pytest.raises(ValueError, match="Applied"):
        c.retire_legacy(container_ids=[QDRANT], confirm=True)
    assert c.retire_legacy(container_ids=[ORPHAN], confirm=True)["retired_containers"] == [ORPHAN]


def test_retire_explicit_and_external_never_touched(tmp_path, keys):
    d = Docker()
    d.add(ORPHAN, "old-proxy")
    d.add(QDRANT, "qdrant", project="unrelated")
    d.add(GRAFANA, "grafana")
    data = topology().model_dump(mode="json")
    data["placement"]["grafana"] = {"host": "storage", "runtime": "external", "url": "https://grafana.example.internal"}
    c = controller(tmp_path, d, t=Topology.model_validate(data))
    with pytest.raises(ValueError, match="confirm"):
        c.retire_legacy(container_ids=[ORPHAN])
    for ident in (QDRANT, GRAFANA):
        with pytest.raises(ValueError):
            c.retire_legacy(container_ids=[ORPHAN, ident], confirm=True)
    assert not d.mutations()
    assert c.retire_legacy(container_ids=[ORPHAN], confirm=True)["retired_containers"] == [ORPHAN]
    assert d.mutations() == [["docker", "--host", "unix:///var/run/docker.sock",
                             "container", "stop", "--time", "90", ORPHAN]]
    with pytest.raises(ValueError, match="managed"):
        c.service_action("stop", "grafana")


def test_local_compose_service_controls_and_dependency_guard(tmp_path, keys):
    d = Docker()
    c = controller(tmp_path, d)
    with pytest.raises(ValueError, match="applied"):
        c.service_action("start", "knowledge")
    c.apply(source=ROOT)
    d.calls.clear()
    with pytest.raises(ValueError, match="dependent services"):
        c.service_action("stop", "knowledge")
    with pytest.raises(ValueError, match="local dependencies"):
        c.service_action("restart", "knowledge", allow_disruption=True)
    assert not d.mutations()
    d.states["qdrant"] = [{"State": "running", "Health": ""}]
    result = c.service_action("restart", "knowledge", allow_disruption=True)
    assert "gateway" in result["dependents"] and "embedding" in result["other_host_or_external_dependencies"]
    stop, up = d.mutations()
    assert stop[-2:] == ["stop", "knowledge"]
    assert up[-1] == "knowledge" and "--no-deps" in up and "--no-build" in up and "--no-recreate" in up
    assert "--pull" in up and "never" in up
    assert c.manifest.exists()
    d.calls.clear()
    c.service_action("stop", "knowledge", allow_disruption=True)
    assert len(d.mutations()) == 1
    with pytest.raises(ValueError, match="managed"):
        c.service_action("start", "inference")


def test_worker_legacy_and_targeted_lifecycle(tmp_path, keys):
    d, native = Docker(), Native()
    native.active.add("strata")
    c = controller(tmp_path, d, native, host="compute")
    with pytest.raises(ValueError, match="Unowned active"):
        c.apply(source=ROOT, adopt_existing=True)
    with pytest.raises(ValueError, match="ownership marker"):
        c.retire_legacy(native_services=["inference"], confirm=True)
    assert native.calls == [] and not d.calls
    native.managed.add("strata")
    with pytest.raises(ValueError, match="explicit adoption"):
        c.apply(source=ROOT)
    assert c.retire_legacy(native_services=["inference"], confirm=True)["retired_native"] == ["inference"]
    c.apply(source=ROOT)
    native.calls.clear()
    with pytest.raises(ValueError, match="dependent services"):
        c.service_action("stop", "inference")
    c.service_action("restart", "inference", allow_disruption=True)
    assert native.calls == [("down", ["strata"]), ("up", ["strata"])]
    assert "embedding" in native.active
    c.service_action("stop", "inference", allow_disruption=True)
    assert "strata" not in native.active and "embedding" in native.active
    c.service_action("start", "inference")
    assert "strata" in native.active
    with pytest.raises(ValueError, match="applied"):
        c.retire_legacy(native_services=["inference"], confirm=True)
    c.down()
    assert not native.active and not c.manifest.exists()
    assert not d.calls


def test_new_native_adoption_preflight_failure_does_not_claim_ownership(tmp_path, keys):
    d, native = Docker(), Native()
    native.active.add("strata")
    native.managed.add("strata")
    c = controller(tmp_path, d, native, host="compute")
    verified = native.validate_existing
    def incompatible(_services):
        raise RuntimeError("different config")
    native.validate_existing = incompatible
    with pytest.raises(RuntimeError, match="different config"):
        c.apply(source=ROOT, adopt_existing=True)
    assert not c.manifest.exists() and not native.calls
    native.validate_existing = verified
    c.apply(source=ROOT, adopt_existing=True)
    assert c.manifest.exists() and native.active == set(c.units)
    assert native.calls == [("up", c.units)]


def test_native_migration_plan_only_local_units(tmp_path, monkeypatch):
    d, native = Docker(), Native()
    native.active.update({"strata", "node-exporter"})
    native.managed.add("strata")
    c = controller(tmp_path, d, native, host="compute")
    monkeypatch.setattr("modern_harness.deployment_migration.shutil.which", lambda name: "/bin/ss")
    plan = c.migration_plan()
    units = {n["service"]: n["disposition"] for n in plan["native"]}
    assert units["inference"] == "adoption_candidate" and units["node"].startswith("unknown")
    assert plan["listeners"] == [{"service": "inference", "address": "0.0.0.0", "port": 8080}]
    assert plan["compose"] == [] and not native.calls and not d.mutations()
