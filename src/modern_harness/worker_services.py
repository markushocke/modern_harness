"""Host-side lifecycle via systemd user transient services; no custom supervisor."""
from dataclasses import dataclass, field
import hashlib
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import time
import httpx
from filelock import FileLock
from .embedding_cache import cache_path

PREFIX = "modern-harness-"
NAMES = ("strata", "embedding", "node-exporter", "gpu-exporter")


def executable(name):
    result = shutil.which(os.path.expanduser(name))
    if not result:
        raise ValueError(f"Executable not found: {name}")
    return str(Path(result).absolute())


@dataclass(frozen=True)
class Service:
    name: str
    argv: tuple[str, ...]
    health: str
    timeout: int
    env: dict[str, str] = field(default_factory=dict)
    revision: str | None = None  # optional saved backend profile revision

    @property
    def unit(self):
        return PREFIX + self.name + ".service"

    @property
    def fingerprint(self):
        data = [self.argv, self.health, self.env]
        if self.revision is not None:
            data.append(self.revision)
        return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def plan(config):
    result = [Service("strata", (executable(config.inference.executable), "serve", "--profile", config.inference.profile),
                      config.inference.url + "/health", config.inference.startup_timeout)] if config.manages("strata") else []
    if config.embedding.enabled and config.manages("embedding"):
        e = config.embedding
        result.append(Service("embedding", (sys.executable, "-m", "uvicorn", "modern_harness.embedding:app",
                              "--host", e.bind, "--port", str(e.port)), e.url + "/health", e.startup_timeout,
                              {"EMBED_MODEL": e.model, "EMBED_THREADS": str(e.threads),
                               "EMBED_CACHE_DIR": str(cache_path(e.cache_dir))}))
    for name, cfg in (("node-exporter", config.monitoring.node), ("gpu-exporter", config.monitoring.gpu)):
        if cfg.enabled and config.manages(name):
            result.append(Service(name, (executable(cfg.executable), *cfg.args), cfg.url + "/metrics", 30))
    return result


def state_dir():
    return Path(os.getenv("XDG_STATE_HOME", str(Path.home() / ".local/state"))) / "modern-harness/worker"


class Services:
    def __init__(self, state=None, runner=subprocess.run, probe=None):
        self.state = Path(state or state_dir())
        self.state.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.runner = runner
        self.probe = probe or self._probe

    def _run(self, argv, **kwargs):
        return self.runner(argv, text=True, **kwargs)

    def active(self, unit):
        result = self._run(["systemctl", "--user", "is-active", unit], capture_output=True)
        if result.returncode not in (0, 3, 4):
            raise RuntimeError(f"Cannot query systemd user service {unit}: {result.stderr.strip()}")
        return result.stdout.strip() in ("active", "activating", "reloading")

    @staticmethod
    def _probe(url):
        with httpx.Client(timeout=3, trust_env=False) as http:
            return http.get(url).is_success

    def wait(self, service):
        deadline = time.monotonic() + service.timeout
        while True:
            if not self.active(service.unit):
                raise RuntimeError(f"{service.unit} exited; inspect harness deploy logs")
            try:
                if self.probe(service.health):
                    return
            except httpx.HTTPError:
                pass
            if time.monotonic() >= deadline:
                raise RuntimeError(f"{service.unit} health timeout at {service.health}")
            time.sleep(1)

    def _marker(self, name):
        return self.state / (name + ".sha256")

    def _owned_fingerprint(self, service):
        marker = self._marker(service.name)
        value = marker.read_text() if marker.is_file() else ""
        if not re.fullmatch(r"[a-f0-9]{64}", value):
            raise RuntimeError(f"{service.unit} already active with unknown ownership; inspect and stop explicitly")
        return value

    def _verify_active(self, service):
        if self._owned_fingerprint(service) != service.fingerprint:
            raise RuntimeError(f"{service.unit} already active with different config; run harness deploy apply")

    def _transitions(self, services, replace_changed):
        result = []
        for s in services:
            running = self.active(s.unit)
            action = "start"
            if running:
                if self._owned_fingerprint(s) == s.fingerprint:
                    action = "keep_running"
                elif replace_changed:
                    action = "stop_and_restart"
                else:
                    self._verify_active(s)
            result.append({"unit": s.unit, "state": "running" if running else "stopped", "action": action})
        return result

    def validate_existing(self, services, *, replace_changed=False):
        """Preflight every unit before any stop; only known, marked units can be replaced."""
        with FileLock(str(self.state / "lock"), timeout=60):
            return self._transitions(services, replace_changed)

    def up(self, services, *, replace_changed=False, before_change=None):
        with FileLock(str(self.state / "lock"), timeout=60):
            transitions = self._transitions(services, replace_changed)
            if before_change:
                before_change(transitions)
            restarted = set()
            # Stop the changed, owned units first, in reverse order. No broad
            # systemd stop, no force kill, and no removal of model/data caches.
            for s, t in reversed(list(zip(services, transitions))):
                if t["action"] != "stop_and_restart":
                    continue
                stopped = self._run(["systemctl", "--user", "stop", s.unit], capture_output=True)
                if stopped.returncode or self.active(s.unit):
                    raise RuntimeError(f"Unable to stop changed unit {s.unit}; deployment not started")
                self._marker(s.name).unlink(missing_ok=True)
                restarted.add(s.name)
            started = []
            try:
                for s in services:
                    marker = self._marker(s.name)
                    if self.active(s.unit):
                        self._verify_active(s)
                    else:
                        # Refuse to adopt an unrelated service answering on the expected port.
                        try:
                            occupied = self.probe(s.health)
                        except httpx.HTTPError:
                            occupied = False
                        if occupied:
                            raise RuntimeError(f"{s.health} already answers; stop unmanaged backend first")
                        argv = ["systemd-run", "--user", "--collect", "--unit=" + s.unit,
                                "--property=Restart=on-failure", "--property=KillMode=control-group",
                                "--property=TimeoutStopSec=90", "--property=WorkingDirectory=" + str(Path.home())]
                        argv.extend("--setenv=" + k + "=" + v for k, v in s.env.items())
                        self._run([*argv, "--", *s.argv], check=True, capture_output=True)
                        started.append(s)
                        marker.write_text(s.fingerprint)
                    self.wait(s)
            except BaseException:
                for s in reversed(started):
                    if not self._run(["systemctl", "--user", "stop", s.unit], capture_output=True).returncode:
                        self._marker(s.name).unlink(missing_ok=True)
                raise
            return [{"unit": s.unit, "health": s.health, "active": True,
                     "action": "restarted" if s.name in restarted else "started" if s in started else "kept_running"}
                    for s in services]

    def down(self, names=NAMES):
        failures = []
        with FileLock(str(self.state / "lock"), timeout=60):
            for name in reversed(names):
                marker = self._marker(name)
                if marker.exists():
                    unit = PREFIX + name + ".service"
                    if self.active(unit) and self._run(["systemctl", "--user", "stop", unit], capture_output=True).returncode:
                        failures.append(unit)
                    else:
                        marker.unlink(missing_ok=True)
        if failures:
            raise RuntimeError("Unable to stop: " + ", ".join(failures))

    def status(self, names=NAMES):
        return [{"unit": PREFIX + n + ".service", "managed": self._marker(n).exists(),
                 "active": self.active(PREFIX + n + ".service")} for n in names]

    def logs(self, names=NAMES):
        return self._run(["journalctl", "--user", "-n", "100", "--no-pager",
                          *[arg for n in names for arg in ("-u", PREFIX + n + ".service")]]).returncode
