"""Execute only the selected machine's part of a validated deployment."""
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import shutil
import tempfile

import httpx
from filelock import FileLock

from . import credentials
from .deployment_model import SERVICES, METRICS, config_dir, local_host, resolve_local_bindings
from .deployment_render import render
from .worker_services import Services, plan, executable, NAMES, PREFIX
from . import deployment_migration


def prometheus_scrapes(http, topology):
    """Check actual scrape results, not just Prometheus process readiness."""
    if "prometheus" not in topology.placement:
        return None
    if topology.runtime("prometheus") != "compose":
        return {"status":"not_qualified","reason":"external_scrape_configuration"}
    expected={ {"gateway":"intelligence_gateway","inference":"inference_proxy"}.get(name,name):
                topology.url(name,"prometheus").rstrip("/") + (topology.inference.metrics_path if name=="inference" else path)
                for name,path in METRICS.items() if name in topology.placement}
    result={"status":"incomplete","jobs":{job:"unknown" for job in sorted(expected)}}
    try:
        # Owner-controlled private endpoint. Return only expected job names and
        # normalized statuses, not target credentials, labels or arbitrary errors.
        response=http.get(topology.url("prometheus")+"/api/v1/targets",params={"state":"active"})
        response.raise_for_status()
        data=response.json()
        targets=data["data"]["activeTargets"]
        if data.get("status")!="success" or not isinstance(targets,list) or len(targets)>10000:
            raise ValueError("Invalid scrape inventory")
        for job in sorted(expected):
            matching=[t for t in targets if t.get("scrapePool")==job]
            result["jobs"][job]=("missing" if not matching else "duplicate" if len(matching)>1 else
                "target_mismatch" if matching[0].get("scrapeUrl")!=expected[job] else
                matching[0]["health"] if matching[0].get("health") in ("up","down") else "unknown")
        result["status"]="passed" if expected and all(v=="up" for v in result["jobs"].values()) else "incomplete"
    except (httpx.HTTPError,ValueError,TypeError,KeyError,AttributeError):
        result["reason"]="scrape_inventory_unavailable"
    return result


def private_dir(path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    st = path.lstat()
    if path.is_symlink() or st.st_uid != os.getuid() or st.st_mode & 0o077:
        raise ValueError(f"Deployment state must be a private directory: {path}")
    return path


def write_json(path, value):
    fd, temp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(value, f, indent=2)
        os.replace(temp, path)
    finally:
        Path(temp).unlink(missing_ok=True)


class Controller:
    def __init__(self, topology, host=None, *, state=None, runner=subprocess.run, native=None):
        self.topology = topology
        self.host = local_host(topology, host)
        root = Path(state or Path(os.getenv("XDG_STATE_HOME", str(Path.home() / ".local/state"))) / "modern-harness/deploy")
        self.state = private_dir(root / topology.deployment.project / self.host)
        self.manifest = self.state / "manifest.json"
        self.runner = runner
        from .managed_tools import ManagedTools
        self.tools = ManagedTools(topology, self.host, state=self.state)
        self.native = native or Services(runner=runner)
        self.names = [n for n in topology.order() if topology.placement[n].host == self.host and topology.runtime(n) in ("compose", "systemd")]
        self.units = [SERVICES[n].container for n in self.names if topology.runtime(n) == "systemd"]
        # Agent/project edits need not regenerate server services.
        data = topology.model_dump(mode="json", exclude={"agent", "workspaces", "intelligence"})
        # Docker authorization is an execution detail, not desired service state.
        # Preserve existing manifest revisions when upgrading or changing access.
        for host_config in data["hosts"].values():
            host_config.pop("docker_sudo", None)
        # Cache location is native service configuration (fingerprinted in its env),
        # not a Compose configuration change. Preserve pre-upgrade revisions.
        data["embedding"].pop("cache_dir", None)
        # Live research changes the gateway environment and service graph;
        # ordinary agent/repository settings remain independent of deployment.
        research = topology.intelligence.lifecycle.research
        if research and research.live:
            data["gateway_live_research"] = research.live.model_dump(mode="json", exclude={"retain"})
        self.revision = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()

    def previous(self):
        return json.loads(self.manifest.read_text()) if self.manifest.exists() else None

    def env(self, group, *, keys):
        env = {k: os.environ[k] for k in ("PATH", "HOME", "XDG_RUNTIME_DIR", "LANG", "LC_ALL", "DOCKER_CONFIG") if k in os.environ}
        if keys:
            for name in group["required"] + group["optional"]:
                if name in credentials.GENERATED_KEYS:
                    value = credentials.generated_key(self.state, name)
                else:
                    credentials.load_key(name, required=name in group["required"])
                    value = os.environ.get(name)
                if value:
                    if any(c.isspace() for c in value) or "$" in value:
                        raise ValueError(f"Invalid credential format: {name}")
                    env[name] = value
            if env.get("HARNESS_GATEWAY_ADMIN_KEY") and env.get("HARNESS_GATEWAY_ADMIN_KEY") == env.get("HARNESS_API_KEY"):
                raise ValueError("Gateway administrator key must be independent")
            if env.get("HARNESS_PROJECT_ADMIN_KEY") and (
                    len(env["HARNESS_PROJECT_ADMIN_KEY"]) < 16 or env["HARNESS_PROJECT_ADMIN_KEY"] in
                    (env.get("HARNESS_API_KEY"), env.get("HARNESS_GATEWAY_ADMIN_KEY"), env.get("HARNESS_REVIEW_KEY"))):
                raise ValueError("Project administrator key must be independent")
            if env.get("HARNESS_RESEARCH_KEY") and env["HARNESS_RESEARCH_KEY"] == os.environ.get("HARNESS_API_KEY"):
                raise ValueError("Research key must be independent")
        return env

    def _run_docker(self, args, *, env, capture, socket=None):
        host = self.topology.hosts[self.host]
        sock = Path(socket or host.docker_socket).expanduser()
        cmd = ["docker", "--host", "unix://" + str(sock), *args]
        if host.docker_sudo:
            # Sudo owns authentication (via the terminal, never a password in
            # Harness). CI/noninteractive commands must have authorization
            # already; never fall back to another identity or socket.
            prefix = ["sudo", "-H"]
            if not sys.stdin.isatty():
                prefix.append("-n")
            # Sudo resets the environment by default. Allow only the specific
            # Compose credentials already selected by env(), not the entire
            # environment or user Docker client config. Names only in argv.
            names = sorted((credentials.FILES.keys() | credentials.GENERATED_KEYS.keys()) & env.keys())
            if names:
                prefix.append("--preserve-env=" + ",".join(names))
            cmd = prefix + ["--"] + cmd
            env = {k: v for k, v in env.items() if k != "DOCKER_CONFIG"}
        return self.runner(cmd, env=env, text=True, capture_output=capture)

    def _docker_error(self, operation, result):
        hint = ""
        if self.topology.hosts[self.host].docker_sudo:
            hint = (" via sudo; check sudo docker container ls and run from an authorized terminal"
                    " (Compose also requires sudo to allow the selected credential environment variables)")
        return RuntimeError(f"Local {operation} failed (exit {result.returncode})" + hint)

    def compose(self, group, *args, keys=False, capture=False, socket=None):
        cmd = ["compose", "--env-file", "/dev/null", "-p", group["project"], "-f", group["file"], *args]
        # Do not expose Docker's full config/environment or secret-bearing
        # command stdout/stderr through exception text.
        result = self._run_docker(cmd, env=self.env(group, keys=keys), capture=capture, socket=socket)
        if result.returncode:
            raise self._docker_error(f"Compose {group['group']} {args[0]}", result)
        return result.stdout if capture else None

    def docker(self, *args):
        result = self._run_docker(args, env=self.env({}, keys=False), capture=True)
        if result.returncode:
            raise self._docker_error("Docker " + " ".join(args[:2]), result)
        return result.stdout

    def native_plan(self, units=None, *, bindings=None):
        if bindings is None:
            bindings = resolve_local_bindings(self.topology, self.host, self.names)
        cfg = self.topology.worker_config(self.host, resolve_tools=False, bindings=bindings)
        if units is not None:
            cfg.local_services = list(units)
        services = plan(cfg)
        if any(s.name == "strata" for s in services):
            t = self.topology
            p = self.runner([executable(cfg.inference.executable), "serve", "--profile", cfg.inference.profile, "--plan"],
                            text=True, capture_output=True, check=True)
            saved_plan = json.loads(p.stdout)["plan"]
            effective = saved_plan["effective"]
            actual = effective.get("host")
            if (effective.get("port") != t.port("inference") or
                    (actual != bindings["inference"] and not (actual == "0.0.0.0" and
                     t.inference.allow_wildcard_listener and t.deployment.private_network))):
                raise ValueError("Saved Strata profile listener does not match placement; adjust the profile or explicitly acknowledge its wildcard listener")
            # A saved profile can change without changing its name or argv.
            revision = saved_plan.get("profile_revision")
            if revision:
                services = [replace(s, revision=str(revision)) if s.name == "strata" else s for s in services]
        return services

    def _compose_snapshot(self, rows):
        result = {}
        for row in rows:
            n = row["logical_service"]
            if row["oneoff"] or n not in self.names or self.topology.runtime(n) != "compose":
                continue
            if n in result:
                raise ValueError(f"Multiple local containers for {n}; inspect migration-plan")
            result[n] = row
        return result

    def _compose_actions(self, before, after=None):
        planned = []
        for n in self.names:
            if self.topology.runtime(n) != "compose":
                continue
            prior = before.get(n)
            state = prior["state"] if prior else "not_created"
            if after is None:
                action = "reconcile" if prior else "start"
            else:
                current = after.get(n)
                if not current or current["state"] != "running":
                    action = "not_observed_running"
                elif prior and prior["id"] != current["id"]:
                    action = "recreated"
                elif prior and state == "running":
                    action = "kept_running"
                else:
                    action = "started"
            planned.append({"service": n, "runtime": "compose", "state": state, "action": action,
                            **({"after": after[n]["state"] if n in after else "not_observed"} if after is not None else {})})
        return planned

    def _native_actions(self, rows):
        by_unit = {PREFIX + SERVICES[n].container + ".service": n for n in self.names
                   if self.topology.runtime(n) == "systemd"}
        return [{"service": by_unit[row["unit"]], "runtime": "systemd", **row} for row in rows]

    def _untouched_actions(self, rows):
        result = []
        external = {n for n, p in self.topology.placement.items()
                    if p.host == self.host and self.topology.runtime(n) == "external"}
        for n in sorted(external):
            observed = next((r["state"] for r in rows if r["logical_service"] == n and not r["oneoff"]), "not_checked")
            result.append({"service": n, "runtime": "external", "state": observed, "action": "leave_untouched"})
        for r in rows:
            n = r["logical_service"]
            if r["state"] in ("running", "restarting", "paused") and (
                    r["oneoff"] or n not in self.names and n not in external):
                result.append({"service": r["name"], "runtime": "legacy_compose",
                               "state": r["state"], "action": "leave_untouched"})
        if self.units:
            for info in self.native.status([n for n in NAMES if n not in self.units]):
                if info["active"]:
                    result.append({"service": info["unit"], "runtime": "unplaced_systemd",
                                   "state": "running", "action": "leave_untouched"})
        return result

    @staticmethod
    def _same_rendered_groups(old, new):
        """Reuse identical generated artifacts so Compose does not recreate
        healthy containers solely because a temporary generation path changed."""
        if not old or not old["groups"] or not new["groups"]:
            return False
        def snapshot(groups):
            roots = {Path(g["file"]).parent for g in groups}
            if len(roots) != 1:
                return None
            root, = roots
            if not root.is_dir():
                return None
            metadata = [{**g, "file": Path(g["file"]).name} for g in groups]
            contents = {str(f.relative_to(root)): f.read_bytes().replace(str(root).encode(), b"<generation>")
                        for f in root.rglob("*") if f.is_file()}
            if any(g["file"] not in contents for g in metadata):
                return None
            return metadata, contents
        a, b = snapshot(old["groups"]), snapshot(new["groups"])
        return a is not None and a == b

    def apply(self, *, source=None, install=False, daily=False, adopt_existing=False, announce=None):
        with FileLock(str(self.state / "lock"), timeout=60):
            old = self.previous()
            has_compose = any(self.topology.runtime(n) == "compose" for n in self.names)
            if old and set(old["names"]) - set(self.names):
                raise ValueError("Managed placements were removed; run deploy down on this host before applying")
            if daily and has_compose and (not old or old["revision"] != self.revision):
                raise ValueError("Run harness deploy apply on this host first (new or changed deployment)")
            if old and old["socket"] != self.topology.hosts[self.host].docker_socket:
                raise ValueError("Docker socket changed; use deploy down first")
            volumes = {n: self.topology.volume(n) for n in self.names if self.topology.volume(n)}
            if old and any(volumes.get(n) != v for n, v in old.get("volumes", {}).items()):
                raise ValueError("Persistent volume assignment changed; run deploy down and perform explicit data migration first")
            bindings = resolve_local_bindings(self.topology, self.host, self.names)
            if daily and old and old["revision"] == self.revision and old.get("bindings") != bindings:
                raise ValueError("Local bind addresses changed or are not recorded; run harness deploy apply first")
            compose_rows = deployment_migration.containers(self) if has_compose and not daily else []
            compose_before = self._compose_snapshot(compose_rows)
            deployment_migration.require_adoption(self, old, adopt_existing and not daily,
                                                  compose_rows=compose_rows if not daily else None)
            if daily and old and old["revision"] == self.revision:
                manifest = old
            else:
                checkout = source or self.topology.hosts[self.host].source
                if checkout is None and (Path.cwd() / "src/modern_harness").is_dir():
                    checkout = Path.cwd()
                if checkout is None and old:
                    checkout = old.get("source")
                folder = Path(tempfile.mkdtemp(prefix="generation-", dir=self.state))
                rendered = render(self.topology, self.host, folder, checkout, bindings=bindings)
                manifest = {"revision": self.revision, "names": self.names, "units": self.units,
                            "socket": self.topology.hosts[self.host].docker_socket, "volumes": volumes,
                            "bindings": bindings,
                            "source": str(Path(checkout).expanduser().resolve()) if checkout else None,
                            "groups": [{"group": r.group, "project": r.project,
                                        "file": str(folder / ("compose." + r.group + ".yaml")),
                                        "required": sorted(r.required_keys), "optional": sorted(r.optional_keys)}
                                       for r in rendered]}
                if not rendered:
                    shutil.rmtree(folder)
                elif self._same_rendered_groups(old, manifest):
                    manifest["groups"] = old["groups"]
                    shutil.rmtree(folder)
            # Validate credentials and saved native profile before changing
            # any processes. Explicit installation is never done by work.
            for group in manifest["groups"]:
                self.env(group, keys=True)
                self.compose(group, "config", "--quiet", keys=True, capture=True)
            native = self.native_plan(bindings=bindings)
            native_before = self.native.validate_existing(native, replace_changed=not daily) if native else []
            untouched = self._untouched_actions(compose_rows) if not daily else []
            service_plan = self._native_actions(native_before) + self._compose_actions(compose_before) + untouched if not daily else []
            if announce and not daily:
                announce("plan", service_plan)
            # Daily work has already resolved its selected worker config. It
            # never installs, and may explicitly opt out of session memory.
            tooling = {} if daily else self.tools.apply(install=install)
            if install and "embedding" in self.units:
                try:
                    from .embedding import prepare
                except ImportError as exc:
                    raise ValueError("Install modern-harness[worker] on the embedding host") from exc
                dimension = prepare(self.topology.embedding.model, self.topology.embedding.threads,
                                    self.topology.embedding.cache_dir)
                if dimension != self.topology.embedding.dimension:
                    raise ValueError("Prepared embedding model dimension does not match topology")
            for group in manifest["groups"]:
                if install:
                    self.compose(group, "pull", "--ignore-buildable", keys=True)
                    self.compose(group, "build", keys=True)
            # Recheck after potentially lengthy installs/builds. Do not claim
            # newly appeared legacy units/containers without explicit adoption.
            if has_compose and not daily:
                refreshed_rows = deployment_migration.containers(self)
                refreshed = self._compose_snapshot(refreshed_rows)
                deployment_migration.require_adoption(self, old, adopt_existing, compose_rows=refreshed_rows)
                if refreshed != compose_before and announce:
                    announce("updated Compose plan", self._compose_actions(refreshed))
                compose_before = refreshed
                untouched = self._untouched_actions(refreshed_rows)
            def commit_ownership(rows):
                nonlocal service_plan
                actual = self._native_actions(rows)
                existing = set((old or {}).get("names", ()))
                if not (adopt_existing and not daily) and any(
                        r["state"] == "running" and r["service"] not in existing for r in actual):
                    raise ValueError("A legacy native unit appeared during deployment; inspect migration-plan and explicitly adopt it")
                if not daily:
                    service_plan = actual + self._compose_actions(compose_before) + untouched
                    if announce and rows != native_before:
                        announce("updated native plan", actual)
                # Record ownership only after the final native preflight under
                # the native lifecycle lock, but before any service change.
                write_json(self.manifest, manifest)
            if native:
                result = self.native.up(native, replace_changed=not daily, before_change=commit_ownership)
            else:
                commit_ownership([])
                result = []
            for group in manifest["groups"]:
                args = ["up", "-d", "--wait", "--wait-timeout", "180", "--no-build", "--pull", "never"]
                if daily:
                    args.append("--no-recreate")
                self.compose(group, *args, keys=True)
            if old and old != manifest:
                self.prune(old, keep=manifest)
            compose_after = self._compose_snapshot(deployment_migration.containers(self)) if has_compose and not daily else {}
            service_results = self._native_actions(result) + self._compose_actions(compose_before, compose_after) + untouched if not daily else []
            if announce and not daily:
                announce("result", service_results)
            return {"host": self.host, "bindings": bindings, "native": result, "compose": [g["group"] for g in manifest["groups"]], "intelligence_tools": tooling,
                    **({"service_plan": service_plan, "service_results": service_results} if not daily else {}),
                    "note": "Compose waits for health checks where defined, otherwise running state"}

    def prune(self, manifest, *, keep=None):
        retained = {Path(g["file"]).parent for g in (keep or {}).get("groups", ())}
        for folder in {Path(g["file"]).parent for g in manifest["groups"]}:
            if folder not in retained and folder.parent == self.state and folder.name.startswith("generation-"):
                shutil.rmtree(folder, ignore_errors=True)

    def down(self):
        with FileLock(str(self.state / "lock"), timeout=60):
            old = self.previous()
            if not old:
                raise ValueError("No applied manifest on this host; no services stopped")
            for info in self.native.status(old["units"]) if old["units"] else []:
                if info["active"] and not info["managed"]:
                    raise ValueError(f"Cannot stop unowned active unit {info['unit']}; manual shutdown only")
            for group in reversed(old["groups"]):
                self.compose(group, "down", socket=old["socket"])
            self.native.down(old["units"])
            self.manifest.unlink()
            self.prune(old)
        return {"host": self.host, "stopped": old["names"], "volumes_preserved": True}

    def migration_plan(self, *, scan_compose=False):
        with FileLock(str(self.state / "lock"), timeout=60):
            return deployment_migration.inventory(self, scan_compose=scan_compose)

    def retire_legacy(self, *, container_ids=(), native_services=(), confirm=False):
        with FileLock(str(self.state / "lock"), timeout=60):
            return deployment_migration.retire(self, container_ids=container_ids,
                                               native_services=native_services, confirm=confirm)

    def _group(self, old, service):
        return next(g for g in old["groups"] if g["group"] == SERVICES[service].group)

    def _dependency_closure(self, service):
        result = set()
        for dep in self.topology.dependencies(service):
            result.add(dep)
            result.update(self._dependency_closure(dep))
        return result

    def _native_owned(self, name):
        info, = self.native.status([SERVICES[name].container])
        if info["active"] and not info["managed"]:
            raise ValueError(f"{info['unit']} is active without a Harness ownership marker; manual shutdown only")
        return info["active"] and info["managed"]

    def _local_running(self, old, service):
        if self.topology.runtime(service) == "systemd":
            return self._native_owned(service)
        data = self.compose(self._group(old, service), "ps", "--all", "--format", "json",
                            SERVICES[service].container, capture=True, socket=old["socket"]).strip()
        if not data:
            return False
        # Compose v2 emits either a JSON array or one JSON object per line.
        records = json.loads(data) if data.startswith("[") else [json.loads(line) for line in data.splitlines()]
        return len(records) == 1 and records[0]["State"] == "running" and records[0].get("Health", "") in ("", "healthy")

    def service_action(self, action, service, *, allow_disruption=False):
        """Mutate exactly one service from the current local manifest."""
        if action not in ("start", "stop", "restart"):
            raise ValueError("Unknown lifecycle action")
        if service not in self.names:
            raise ValueError("Select a managed service on this host (external and foreground services are not controlled)")
        with FileLock(str(self.state / "lock"), timeout=60):
            old = self.previous()
            if not old or old["revision"] != self.revision or service not in old["names"]:
                raise ValueError("No current applied placement; run harness deploy apply first")
            dependents = [n for n in self.topology.order() if service in self._dependency_closure(n)]
            if action != "start" and dependents and not allow_disruption:
                raise ValueError("May interrupt dependent services: " + ", ".join(dependents) +
                                 "; use --allow-disruption to stop/restart only the selected service")
            deps = self._dependency_closure(service)
            local = [n for n in self.topology.order() if n in deps and n in self.names]
            unchecked = [n for n in self.topology.order() if n in deps and n not in self.names]
            bindings = {}
            if action != "stop":
                bindings = resolve_local_bindings(self.topology, self.host, self.names)
                if old.get("bindings") != bindings:
                    raise ValueError("Local bind addresses changed or are not recorded; run harness deploy apply first")
                not_running = [n for n in local if not self._local_running(old, n)]
                if not_running:
                    raise ValueError("Start local dependencies first: " + ", ".join(not_running))
            unit = SERVICES[service].container
            if self.topology.runtime(service) == "systemd":
                self._native_owned(service)
                services = self.native_plan([unit], bindings=bindings) if action != "stop" else []
                if services:
                    self.native.validate_existing(services)
                if action != "start":
                    self.native.down([unit])
                if action != "stop":
                    self.native.up(services)
            else:
                group = self._group(old, service)
                # Validate credentials/config before stopping for a restart.
                if action != "stop":
                    self.compose(group, "config", "--quiet", keys=True, capture=True, socket=old["socket"])
                if action != "start":
                    self.compose(group, "stop", unit, socket=old["socket"])
                if action != "stop":
                    self.compose(group, "up", "-d", "--no-deps", "--no-build", "--pull", "never",
                                 "--no-recreate", "--wait", "--wait-timeout", "180", unit,
                                 keys=True, socket=old["socket"])
            return {"host": self.host, "service": service, "action": action,
                    "dependents": dependents, "other_host_or_external_dependencies": unchecked,
                    "volumes_preserved": True}

    def status(self):
        old = self.previous()
        result = self.topology.describe()
        result.update(host=self.host, applied=bool(old), current=bool(old and old["revision"] == self.revision))
        result["local_docker_sudo"] = self.topology.hosts[self.host].docker_sudo
        result["last_applied_bindings"] = old.get("bindings") if old else None
        result["local_intelligence_tools"] = self.tools.status()
        result["local_native"] = self.native.status(self.units) if self.units else []
        result["local_compose"] = {}
        for group in old["groups"] if old else []:
            result["local_compose"][group["group"]] = self.compose(group, "ps", "--all", "--format", "json", capture=True, socket=old["socket"])
        return result

    def doctor(self):
        result = self.status()
        checks = {}
        with httpx.Client(timeout=3, trust_env=False, follow_redirects=False) as http:
            for n in self.topology.order():
                t = self.topology
                if n == "agent":
                    continue
                if t.runtime(n) == "compose" and not t.published(n):
                    checks[n] = "internal: inspect on owner host"
                    continue
                url = t.url(n)
                if url.startswith("http://127.0.0.1:") and t.placement[n].host != self.host:
                    checks[n] = "not observable from this host"
                    continue
                # A protected endpoint can be reachable but not verified ready.
                try:
                    r = http.get(url + SERVICES[n].health)
                    checks[n] = "healthy" if r.is_success else "HTTP " + str(r.status_code)
                except httpx.HTTPError:
                    checks[n] = "unreachable"
            result["prometheus_scrapes"] = prometheus_scrapes(http, self.topology)
        result["endpoint_checks"] = checks
        return result

    def logs(self, service):
        if service not in self.names:
            raise ValueError("Select a managed service on this host; use deploy plan to see its owner")
        if self.topology.runtime(service) == "systemd":
            return self.native.logs([SERVICES[service].container])
        old = self.previous()
        if not old:
            raise ValueError("No applied manifest")
        group = next(g for g in old["groups"] if g["group"] == SERVICES[service].group)
        self.compose(group, "logs", "--tail", "100", SERVICES[service].container, socket=old["socket"])
        return 0
