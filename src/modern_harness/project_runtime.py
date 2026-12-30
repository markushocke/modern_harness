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
                                                    if k != "HARNESS_PROJECT_RUNTIME")):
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


def collect_gateway_events(http, url, token):
    """Trusted owner callback; never grant the sandbox the event database."""
    import httpx
    from .project_events import Event, EventStore, host_event, MAX_REMOTE_EVENTS
    from .project_namespace import ProjectGeneration
    from uuid import UUID
    session = UUID(os.environ["HARNESS_PROJECT_SESSION_ID"])
    scope = ProjectGeneration(project_id=UUID(os.environ["HARNESS_PROJECT_ID"]),
                              generation=int(os.environ["HARNESS_PROJECT_GENERATION_NUMBER"]))
    store = EventStore(root() / "events.db", scope)
    try:
        response = http.get(url + "/events", headers={"Authorization": "Bearer " + token})
        response.raise_for_status()
        value = response.json()
        records = value["events"]
        lost = value["lost"]
        if len(records) > MAX_REMOTE_EVENTS or type(lost) is not int or lost < 0:
            raise ValueError("Invalid gateway trace")
        events = [Event.model_validate(record) for record in records]
        if any(event.session_id != session or event.producer != "gateway" for event in events):
            raise ValueError("Gateway project trace scope mismatch")
        store.add_many(events, lost=lost)
        result = http.get(url + "/audit", headers={"Authorization": "Bearer " + token})
        result.raise_for_status()
        store.summarize_audit(session, result.json())
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        store.add(host_event(session, "gateway_trace", "unavailable", component="observability"))


def lifecycle_event(stage, outcome, *, count=None):
    if root() is None or not os.getenv("HARNESS_PROJECT_SESSION_ID"):
        return
    from .project_events import EventStore, host_event
    from .project_namespace import ProjectGeneration
    from uuid import UUID
    scope = ProjectGeneration(project_id=UUID(os.environ["HARNESS_PROJECT_ID"]),
                              generation=int(os.environ["HARNESS_PROJECT_GENERATION_NUMBER"]))
    session = UUID(os.environ["HARNESS_PROJECT_SESSION_ID"])
    store = EventStore(root() / "events.db", scope)
    store.add(host_event(session, stage, outcome, component="lifecycle", count=count))
