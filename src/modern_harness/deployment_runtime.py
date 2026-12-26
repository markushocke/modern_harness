"""Execute only the selected machine's part of a validated deployment."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import shutil
import tempfile

import httpx
from filelock import FileLock

from . import credentials
from .deployment_model import SERVICES, config_dir, local_host
from .deployment_render import render
from .worker_services import Services, plan, executable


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
                credentials.load_key(name, required=name in group["required"])
                if os.environ.get(name):
                    value = os.environ[name]
                    if any(c.isspace() for c in value) or "$" in value:
                        raise ValueError(f"Invalid credential format: {name}")
                    env[name] = value
            if env.get("HARNESS_GATEWAY_ADMIN_KEY") and env.get("HARNESS_GATEWAY_ADMIN_KEY") == env.get("HARNESS_API_KEY"):
                raise ValueError("Gateway administrator key must be independent")
            if env.get("HARNESS_RESEARCH_KEY") and env["HARNESS_RESEARCH_KEY"] == os.environ.get("HARNESS_API_KEY"):
                raise ValueError("Research key must be independent")
        return env

    def compose(self, group, *args, keys=False, capture=False, socket=None):
        sock = Path(socket or self.topology.hosts[self.host].docker_socket).expanduser()
        cmd = ["docker", "--host", "unix://" + str(sock), "compose", "--env-file", "/dev/null",
               "-p", group["project"], "-f", group["file"], *args]
        # Do not expose Docker's full config/environment or secret-bearing
        # command stdout/stderr through exception text.
        result = self.runner(cmd, env=self.env(group, keys=keys), text=True, capture_output=capture)
        if result.returncode:
            raise RuntimeError(f"Local Compose {group['group']} {args[0]} failed (exit {result.returncode})")
        return result.stdout if capture else None

    def native_plan(self):
        cfg = self.topology.worker_config(self.host, resolve_tools=False)
        services = plan(cfg)
        if "strata" in self.units:
            t = self.topology
            p = self.runner([executable(cfg.inference.executable), "serve", "--profile", cfg.inference.profile, "--plan"],
                            text=True, capture_output=True, check=True)
            effective = json.loads(p.stdout)["plan"]["effective"]
            actual = effective.get("host")
            if (effective.get("port") != t.port("inference") or
                    (actual != t.bind("inference") and not (actual == "0.0.0.0" and
                     t.inference.allow_wildcard_listener and t.deployment.private_network))):
                raise ValueError("Saved Strata profile listener does not match placement; adjust the profile or explicitly acknowledge its wildcard listener")
        return services

    def apply(self, *, source=None, install=False, daily=False):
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
            if daily and old and old["revision"] == self.revision:
                manifest = old
            else:
                checkout = source or self.topology.hosts[self.host].source
                if checkout is None and (Path.cwd() / "src/modern_harness").is_dir():
                    checkout = Path.cwd()
                if checkout is None and old:
                    checkout = old.get("source")
                folder = Path(tempfile.mkdtemp(prefix="generation-", dir=self.state))
                rendered = render(self.topology, self.host, folder, checkout)
                manifest = {"revision": self.revision, "names": self.names, "units": self.units,
                            "socket": self.topology.hosts[self.host].docker_socket, "volumes": volumes,
                            "source": str(Path(checkout).expanduser().resolve()) if checkout else None,
                            "groups": [{"group": r.group, "project": r.project,
                                        "file": str(folder / ("compose." + r.group + ".yaml")),
                                        "required": sorted(r.required_keys), "optional": sorted(r.optional_keys)}
                                       for r in rendered]}
            # Validate credentials and saved native profile before changing
            # any processes. Explicit installation is never done by work.
            for group in manifest["groups"]:
                self.env(group, keys=True)
                self.compose(group, "config", "--quiet", keys=True, capture=True)
            native = self.native_plan()
            # Daily work has already resolved its selected worker config. It
            # never installs, and may explicitly opt out of session memory.
            tooling = {} if daily else self.tools.apply(install=install)
            if install and "embedding" in self.units:
                try:
                    from .embedding import prepare
                except ImportError as exc:
                    raise ValueError("Install modern-harness[worker] on the embedding host") from exc
                dimension = prepare(self.topology.embedding.model, self.topology.embedding.threads)
                if dimension != self.topology.embedding.dimension:
                    raise ValueError("Prepared embedding model dimension does not match topology")
            for group in manifest["groups"]:
                if install:
                    self.compose(group, "pull", "--ignore-buildable", keys=True)
                    self.compose(group, "build", keys=True)
            # Save ownership before starting so a partial failure remains
            # inspectable/stoppable. Existing data volumes are never deleted.
            write_json(self.manifest, manifest)
            result = self.native.up(native) if native else []
            for group in manifest["groups"]:
                args = ["up", "-d", "--wait", "--wait-timeout", "180", "--no-build", "--pull", "never"]
                if daily:
                    args.append("--no-recreate")
                self.compose(group, *args, keys=True)
            if old and old != manifest:
                self.prune(old)
            return {"host": self.host, "native": result, "compose": [g["group"] for g in manifest["groups"]], "intelligence_tools": tooling,
                    "note": "Compose waits for health checks where defined, otherwise running state"}

    def prune(self, manifest):
        for folder in {Path(g["file"]).parent for g in manifest["groups"]}:
            if folder.parent == self.state and folder.name.startswith("generation-"):
                shutil.rmtree(folder, ignore_errors=True)

    def down(self):
        with FileLock(str(self.state / "lock"), timeout=60):
            old = self.previous()
            if not old:
                raise ValueError("No applied manifest on this host; no services stopped")
            for group in reversed(old["groups"]):
                self.compose(group, "down", socket=old["socket"])
            self.native.down(old["units"])
            self.manifest.unlink()
            self.prune(old)
        return {"host": self.host, "stopped": old["names"], "volumes_preserved": True}

    def status(self):
        old = self.previous()
        result = self.topology.describe()
        result.update(host=self.host, applied=bool(old), current=bool(old and old["revision"] == self.revision))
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
