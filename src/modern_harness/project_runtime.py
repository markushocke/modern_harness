"""Project-local host paths and child environment; deployment state is unchanged."""
from contextlib import contextmanager
from pathlib import Path
import os

from .worker_services import state_dir as deployment_state


def root():
    value = os.getenv("HARNESS_PROJECT_RUNTIME")
    return Path(value) if value else None


def state_dir():
    return (root() / "state") if root() is not None else deployment_state()


def cache_dir():
    return root() / "cache" if root() is not None else (Path.home() / ".cache/modern-harness").resolve()


def child_paths():
    if root() is None:
        return {}
    base = root() / "agent"
    result = {"HOME": str(base / "home"), "XDG_DATA_HOME": str(base / "data"),
              "XDG_CONFIG_HOME": str(base / "config"), "XDG_CACHE_HOME": str(base / "cache"),
              "XDG_STATE_HOME": str(base / "state"), "XDG_RUNTIME_DIR": str(base / "run"),
              "TMPDIR": str(base / "tmp"), "HARNESS_PROJECT_RUNTIME": str(root())}
    return result


def writable_agent_paths():
    """Grant application leaves, never a parent of native nono state.

    Both HOME/.nono and XDG_STATE_HOME/nono are protected by nono. Keep
    HOME and the XDG roots unchanged so the profile and existing application
    state continue to resolve consistently. Native nono configuration and
    other journals are not included in the extra CLI grants.
    """
    paths = child_paths()
    if not paths:
        return ()
    return (
        *(Path(paths[name]) / "opencode" for name in
          ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME")),
        Path(paths["XDG_DATA_HOME"]) / "opentui",
        Path(paths["XDG_RUNTIME_DIR"]),
        Path(paths["TMPDIR"]),
    )


def tool_journal_path():
    """Validate the exact pre-created collector journal before granting its inode."""
    from .tool_telemetry import JOURNAL_ENV
    from uuid import UUID
    import stat

    value = os.getenv(JOURNAL_ENV)
    if root() is None or value is None:
        return None
    path = Path(value)
    try:
        session = UUID(path.name.removeprefix("tool-events-").removesuffix(".jsonl"))
        expected = root() / "agent" / f"tool-events-{session}.jsonl"
        active = os.getenv("HARNESS_PROJECT_SESSION_ID")
        if active is not None and UUID(active) != session:
            raise ValueError("Unexpected project tool journal session")
        if path != expected or path.resolve(strict=True) != expected:
            raise ValueError("Unexpected project tool journal path")
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_mode & 0o077 or info.st_nlink != 1):
            raise ValueError("Unsafe project tool journal")
    except (OSError, ValueError) as exc:
        raise ValueError("Invalid project tool journal; refusing filesystem grant") from exc
    return path


@contextmanager
def use(directory, *, key=None):
    """CLI owner process only; never change the shared backend/credentials."""
    items = {"HARNESS_PROJECT_RUNTIME": str(directory)}
    if key is not None:
        items["HARNESS_API_KEY"] = key
    old = {name: os.environ.get(name) for name in items}
    os.environ.update(items)
    try:
        yield
    finally:
        for name, value in old.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def prepare():
    if root() is None:
        raise ValueError("Project scope required")
    for path in (root(), state_dir(), cache_dir(), *(Path(v) for k, v in child_paths().items()
                                                    if k != "HARNESS_PROJECT_RUNTIME"),
                 *writable_agent_paths()):
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        if path.is_symlink() or path.resolve() != path or not path.is_dir():
            raise ValueError("Unsafe project runtime directory")


@contextmanager
def isolation_canary():
    """Probe actual legacy OpenCode/XDG directories plus private project parents.

    A profile granting the old directories is rejected before OpenCode starts.
    No actual conversation or credential content is read by the probe.
    """
    if root() is None:
        yield []
        return
    import tempfile
    from contextlib import ExitStack
    home = Path.home()
    directories = {root().parent, root().parent.parent,
                   cache_dir().parent.parent,  # private project parent
                   Path(os.getenv("XDG_DATA_HOME", str(home / ".local/share"))) / "opencode",
                   Path(os.getenv("XDG_CACHE_HOME", str(home / ".cache"))) / "opencode",
                   Path(os.getenv("XDG_STATE_HOME", str(home / ".local/state"))) / "opencode",
                   Path(os.getenv("XDG_CONFIG_HOME", str(home / ".config"))) / "opencode",
                   (home / ".cache/modern-harness")}
    # These are owner/native runtime paths, not application state. Probe
    # existing roots only; never create a legacy nono state directory merely
    # for the check.
    paths = child_paths()
    directories.update({root() / "agent", Path(paths["HOME"]) / ".nono",
                        Path(paths["XDG_STATE_HOME"]) / "nono"})
    directories.discard(root())
    with ExitStack() as stack:
        paths = []
        for directory in sorted(directories):
            # A missing legacy directory contains no data. Existing directories
            # receive an ephemeral random marker, never a real credential.
            if not directory.is_dir():
                continue
            fd, marker = tempfile.mkstemp(prefix=".mh-isolation-", dir=directory)
            os.close(fd)
            stack.callback(Path(marker).unlink, missing_ok=True)
            paths.append(marker)
        yield paths


class GatewayCollector:
    """Trusted owner pulls metadata while the agent runs; no sandbox DB access."""
    def __init__(self, http, url, token, *, interval=2):
        from threading import Event, Thread
        from .project_events import EventStore
        from .project_namespace import ProjectGeneration
        from uuid import UUID
        self.session = UUID(os.environ["HARNESS_PROJECT_SESSION_ID"])
        scope = ProjectGeneration(project_id=UUID(os.environ["HARNESS_PROJECT_ID"]),
                                  generation=int(os.environ["HARNESS_PROJECT_GENERATION_NUMBER"]))
        self.store = EventStore(root() / "events.db", scope)
        self.http, self.url = http, url
        self.headers = {"Authorization": "Bearer " + token}
        self.interval = interval
        self.stop = Event()
        self.thread = Thread(target=self._run, name="project-event-collector", daemon=True)
        self.unavailable = False
        self.cursor = {}

    def _poll(self, *, final=False):
        from .project_events import host_event
        try:
            response = self.http.get(self.url + "/events", headers=self.headers, params=self.cursor)
            response.raise_for_status()
            stream, after = self.store.ingest_gateway(self.session, response.json())
            self.cursor = {"stream_id": stream, "after": after}
            if self.unavailable:
                self.store.add(host_event(self.session, "gateway_trace", "recovered", component="observability"))
            self.unavailable = False
        except Exception:
            if not self.unavailable or final:
                self.store.add(host_event(self.session, "gateway_trace", "unavailable", component="observability"))
            self.unavailable = True

    def _run(self):
        import sys
        while not self.stop.is_set():
            try:
                self._poll()
            except Exception:
                # A local disk error must not terminate agent execution.
                print("Warning: project event persistence unavailable.", file=sys.stderr)
            if self.stop.wait(self.interval):
                return

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.stop.set()
        self.thread.join()
        # Last window and audit before revoking the gateway credential.
        self._poll(final=True)
        try:
            result = self.http.get(self.url + "/audit", headers=self.headers)
            result.raise_for_status()
            self.store.summarize_audit(self.session, result.json())
        except Exception:
            from .project_events import host_event
            self.store.add(host_event(self.session, "gateway_audit", "unavailable", component="observability"))


class KnowledgeCollector(GatewayCollector):
    """Owner drains the project-generation Knowledge API event log."""
    def _poll(self, *, final=False):
        from .project_events import Event, host_event
        try:
            # One page per poll; bounded final drain. Cursor is a server row ID,
            # not a model-provided trace ID. Deduplicate after a failed retry.
            for _ in range(200 if final else 1):
                response = self.http.get("/internal/projects/events", headers=self.headers,
                                         params={"after": self.cursor.get("after", 0)})
                response.raise_for_status()
                result = response.json()
                rows = result["events"]
                if not isinstance(rows, list) or len(rows) > 256:
                    raise ValueError("Invalid Knowledge trace page")
                after = self.cursor.get("after", 0)
                validated = []
                for item in rows:
                    idx = item["id"]
                    if (type(idx) is not int or idx <= after or
                        item["project_id"] != str(self.store.generation.project_id) or
                        item["generation"] != self.store.generation.generation):
                        raise ValueError("Knowledge trace scope mismatch")
                    event = Event.model_validate({k:v for k,v in item.items()
                                                  if k not in ("id","project_id","generation")})
                    if event.producer != "knowledge" or event.session_id != self.session:
                        raise ValueError("Knowledge event session mismatch")
                    validated.append(event.model_copy(update={"sequence":idx,"stream_id":self.session}))
                    after = idx
                self.store.add_many(validated)
                self.cursor["after"] = after
                lost = result["known_lost"]
                if type(lost) is not int or lost < 0:
                    raise ValueError("Invalid Knowledge retention counter")
                if lost > self.cursor.get("lost",0):
                    self.store.add(host_event(self.session,"knowledge_retention","incomplete",
                                              component="observability",count=min(lost,10**9)))
                    self.cursor["lost"] = lost
                if len(rows) < 256:
                    break
            if self.unavailable:
                self.store.add(host_event(self.session,"knowledge_trace","recovered",component="observability"))
            self.unavailable = False
        except Exception:
            if not self.unavailable or final:
                self.store.add(host_event(self.session,"knowledge_trace","unavailable",component="observability"))
            self.unavailable = True

    def __exit__(self, *exc):
        self.stop.set()
        self.thread.join()
        try:
            self._poll(final=True)
        except (OSError, __import__("sqlite3").Error):
            import sys
            print("Warning: final Knowledge trace persistence unavailable.",file=sys.stderr)


def component_event(stage, outcome, *, component, count=None, trace=None, duration_ms=None, span_id=None,parent_span_id=None):
    if root() is None or not os.getenv("HARNESS_PROJECT_SESSION_ID"):
        return
    from .project_events import EventStore, host_event
    from .project_namespace import ProjectGeneration
    from uuid import UUID
    scope = ProjectGeneration(project_id=UUID(os.environ["HARNESS_PROJECT_ID"]),
                              generation=int(os.environ["HARNESS_PROJECT_GENERATION_NUMBER"]))
    session = UUID(os.environ["HARNESS_PROJECT_SESSION_ID"])
    store = EventStore(root() / "events.db", scope)
    try:
        store.add(host_event(session, stage, outcome, component=component, count=count,
                             trace=trace, duration_ms=duration_ms,span_id=span_id,parent_span_id=parent_span_id))
    except (OSError, __import__("sqlite3").Error):
        import sys
        print("Warning: project component event unavailable.", file=sys.stderr)


def lifecycle_event(stage, outcome, *, count=None):
    component_event(stage,outcome,component="lifecycle",count=count)


@contextmanager
def host_span(component, stage, *, trace_id=None,parent_span_id=None):
    import time
    from uuid import uuid4
    trace, span, started = trace_id or uuid4(), uuid4(), time.monotonic()
    component_event(stage,"started",component=component,trace=trace,span_id=span,parent_span_id=parent_span_id)
    result = {"outcome":"completed"}
    try:
        yield result
    except BaseException:
        result["outcome"]="failed"
        raise
    finally:
        component_event(stage,result["outcome"],component=component,trace=trace,
                        duration_ms=int((time.monotonic()-started)*1000),span_id=span,parent_span_id=parent_span_id)
