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
        self.fingerprints = {}
        self.calls = []

    def status(self, names):
        return [{"unit": "modern-harness-" + n + ".service", "managed": n in self.managed,
                 "active": n in self.active} for n in names]

    def validate_existing(self, services, *, replace_changed=False):
        result = []
        for s in services:
            running = s.name in self.active
            assert not running or s.name in self.managed
            changed = running and self.fingerprints.get(s.name, s.fingerprint) != s.fingerprint
            if changed and not replace_changed:
                raise RuntimeError("different config")
            result.append({"unit": s.unit, "state": "running" if running else "stopped",
                           "action": "stop_and_restart" if changed else "keep_running" if running else "start"})
        return result

    def down(self, names):
        self.calls.append(("down", list(names)))
        self.active.difference_update(names)
        self.managed.difference_update(names)

    def up(self, services, *, replace_changed=False, before_change=None):
        rows = self.validate_existing(services, replace_changed=replace_changed)
        if before_change:
            before_change(rows)
        names = [s.name for s in services]
        for s, row in zip(services, rows):
            if row["action"] == "stop_and_restart":
                self.down([s.name])
        self.calls.append(("up", names))
        self.active.update(names)
        self.managed.update(names)
        self.fingerprints.update({s.name: s.fingerprint for s in services})
        actions = {"stop_and_restart": "restarted", "keep_running": "kept_running", "start": "started"}
        return [{"unit": s.unit, "active": True, "action": actions[row["action"]]} for s, row in zip(services, rows)]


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
    original_groups = c.previous()["groups"]
    c.apply(source=ROOT)  # later normal operation needs no repeated adoption
    assert c.previous()["groups"] == original_groups  # identical render does not force recreation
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
    def incompatible(_services, **_kwargs):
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


def test_deploy_reconciles_changed_adopted_native_and_leaves_other_units(tmp_path, keys):
    d, native = Docker(), Native()
    native.active.update({"strata", "embedding", "node-exporter"})
    native.managed.update(native.active)
    native.fingerprints.update(strata="old", embedding="old")
    # Keep one selected unit unchanged and one unplaced legacy unit untouched.
    data = topology().model_dump(mode="json")
    del data["placement"]["node"]
    t = Topology.model_validate(data)
    c = controller(tmp_path, d, native, t=t, host="compute")
    reports = []
    with pytest.raises(ValueError, match="explicit adoption"):
        c.apply(source=ROOT)
    assert not native.calls and not reports
    result = c.apply(source=ROOT, adopt_existing=True, announce=lambda phase, rows: reports.append((phase, rows)))
    plan = {r["service"]: r["action"] for r in result["service_plan"]}
    assert plan["inference"] == plan["embedding"] == "stop_and_restart"
    assert plan["modern-harness-node-exporter.service"] == "leave_untouched"
    assert "node-exporter" in native.active
    assert native.calls[:2] == [("down", ["strata"]), ("down", ["embedding"])]
    finished = {r["service"]: r["action"] for r in result["service_results"]}
    assert finished["inference"] == finished["embedding"] == "restarted"
    assert [phase for phase, _ in reports] == ["plan", "result"]
    native.calls.clear()
    result = c.apply(source=ROOT)
    assert not any(action == "down" for action, _ in native.calls)
    assert next(r for r in result["service_results"] if r["service"] == "inference")["action"] == "kept_running"
    native.fingerprints["strata"] = "changed"
    native.calls.clear()
    with pytest.raises(RuntimeError, match="different config"):
        c.apply(daily=True)
    assert native.calls == []


def test_compose_transition_report_uses_observed_container_id(tmp_path, keys):
    d = Docker()
    d.add(QDRANT, "qdrant", mounts=[{"Type": "volume", "Name": "modern_harness_qdrant", "Destination": "/qdrant/storage"}])
    d.add(GRAFANA, "grafana")
    d.add(ORPHAN, "old-proxy")
    old_gateway, new_gateway, new_knowledge = "e" * 64, "f" * 64, "1" * 64
    d.add(old_gateway, "gateway")
    data = topology().model_dump(mode="json")
    data["placement"]["grafana"] = {"host": "storage", "runtime": "external", "url": "https://grafana.example.internal"}
    c = controller(tmp_path, d, t=Topology.model_validate(data))
    def reconcile(argv, **kwargs):
        result = d(argv, **kwargs)
        if argv[3:4] == ["compose"] and "up" in argv:
            d.rows.pop(old_gateway, None)
            d.add(new_gateway, "gateway")
            d.add(new_knowledge, "knowledge")
        return result
    c.runner = reconcile
    report = c.apply(source=ROOT, adopt_existing=True)
    plan = {r["service"]: r for r in report["service_plan"]}
    actual = {r["service"]: r for r in report["service_results"]}
    assert plan["routing"]["state"] == "running" and plan["routing"]["action"] == "reconcile"
    assert actual["routing"]["action"] == "recreated"
    assert actual["qdrant"]["action"] == "kept_running"
    assert actual["knowledge"]["action"] == "started"
    assert actual["grafana"]["state"] == "running" and actual["grafana"]["action"] == "leave_untouched"
    assert actual["legacy-old-proxy"]["action"] == "leave_untouched"
    assert not any("stop" in a or "--remove-orphans" in a for a in d.mutations())


def test_install_failure_does_not_stop_changed_services(tmp_path, keys):
    d, native = Docker(), Native()
    native.active.update({"strata", "embedding"})
    native.managed.update(native.active)
    native.fingerprints.update(strata="old", embedding="old")
    c = controller(tmp_path, d, native, host="compute")
    def failed_install(**kwargs):
        raise RuntimeError("fixture installation failed")
    c.tools.apply = failed_install
    with pytest.raises(RuntimeError, match="installation failed"):
        c.apply(source=ROOT, install=True, adopt_existing=True)
    assert native.calls == [] and native.active == {"strata", "embedding"}
    assert not c.manifest.exists()


def test_deploy_notice_preserves_json_stdout(capsys):
    from modern_harness.deployment_cli import announce_deployment
    announce_deployment("plan", [
        {"service": "inference", "state": "running", "action": "stop_and_restart"},
        {"service": "embedding", "state": "running", "action": "keep_running"},
        {"service": "grafana", "state": "not_checked", "action": "leave_untouched"},
    ])
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "inference: running -> stop and restart" in captured.err
    assert "embedding: running -> keep running" in captured.err
    assert "grafana: not_checked -> leave untouched" in captured.err


def test_late_unapproved_native_appearance_does_not_claim_ownership(tmp_path, keys):
    d, native = Docker(), Native()
    c = controller(tmp_path, d, native, host="compute")
    def during_install(**kwargs):
        native.active.add("strata")
        native.managed.add("strata")
        native.fingerprints["strata"] = "old"
        return {}
    c.tools.apply = during_install
    with pytest.raises(ValueError, match="appeared during deployment"):
        c.apply(source=ROOT)
    assert native.calls == [] and native.active == {"strata"}
    assert not c.manifest.exists()


def sudo_topology():
    data = topology().model_dump(mode="json")
    data["hosts"]["storage"]["docker_sudo"] = True
    return Topology.model_validate(data)


def test_sudo_is_host_local_and_not_service_revision(tmp_path, keys):
    normal = topology()
    elevated = sudo_topology()
    assert not normal.hosts["storage"].docker_sudo
    assert elevated.hosts["storage"].docker_sudo
    assert not elevated.hosts["compute"].docker_sudo
    for host in ("storage", "compute"):
        before = controller(tmp_path, Docker(), t=normal, host=host)
        after = controller(tmp_path, Docker(), t=elevated, host=host)
        assert before.revision == after.revision
    c = controller(tmp_path, Docker(), t=elevated, host="compute")
    c.apply(source=ROOT)
    c.down()
    assert not c.runner.calls  # only nonprivileged native operations


def test_sudo_docker_lifecycle_scoped_credentials(tmp_path, keys, monkeypatch):
    from modern_harness import credentials
    monkeypatch.setattr("modern_harness.deployment_runtime.sys.stdin", SimpleNamespace(isatty=lambda: False))
    monkeypatch.setenv("DOCKER_CONFIG", "/user/fixture-config")
    monkeypatch.setenv("HARNESS_RESEARCH_KEY", "unrelated-fixture")
    d = Docker()
    d.add(ORPHAN, "old-proxy")
    d.add(QDRANT, "qdrant", mounts=[{"Type": "volume", "Name": "modern_harness_qdrant", "Destination": "/qdrant/storage"}])
    d.states["qdrant"] = [{"State": "running", "Health": ""}]
    calls = []

    def runner(argv, **kwargs):
        if argv[0] == "ss":
            return d(argv, **kwargs)
        calls.append((argv, kwargs))
        end = argv.index("--")
        assert argv[:3] == ["sudo", "-H", "-n"]
        env = kwargs["env"]
        names = sorted(credentials.FILES.keys() & env.keys())
        assert argv[3:end] == (["--preserve-env=" + ",".join(names)] if names else [])
        assert "DOCKER_CONFIG" not in env and "DOCKER_HOST" not in env
        assert "HARNESS_RESEARCH_KEY" not in env
        assert all(env[n] not in " ".join(argv) for n in names)
        return d(argv[end + 1:], **kwargs)

    c = controller(tmp_path, runner, t=sudo_topology())
    c.migration_plan()
    c.apply(source=ROOT, install=True, adopt_existing=True)
    assert c.status()["local_docker_sudo"] is True
    c.logs("knowledge")
    c.service_action("restart", "knowledge", allow_disruption=True)
    c.retire_legacy(container_ids=[ORPHAN], confirm=True)
    c.apply(daily=True)
    c.down()
    assert not c.manifest.exists()
    assert any("inspect" in a for a, _ in calls)
    for operation in ("config", "pull", "build", "up", "ps", "logs", "stop", "down"):
        assert any("compose" in a and operation in a for a, _ in calls)
    assert any("HARNESS_API_KEY" in kw["env"] for _, kw in calls)
    assert any(a[-1] == ORPHAN and "stop" in a for a, _ in calls)


def test_sudo_error_no_fallback_or_manifest(tmp_path, keys, monkeypatch):
    monkeypatch.setattr("modern_harness.deployment_runtime.sys.stdin", SimpleNamespace(isatty=lambda: True))
    calls = []

    def denied(argv, **kwargs):
        calls.append(argv)
        return SimpleNamespace(returncode=1, stdout="fixture-sensitive", stderr="fixture-sensitive")

    c = controller(tmp_path, denied, t=sudo_topology())
    with pytest.raises(RuntimeError, match="via sudo") as err:
        c.apply(source=ROOT)
    assert "fixture-sensitive" not in str(err.value)
    assert len(calls) == 1
    assert calls[0][:4] == ["sudo", "-H", "--", "docker"]  # tty can authenticate
    assert not c.manifest.exists()
