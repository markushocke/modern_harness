"""Owned, debounced repository change watcher. Events trigger reconciliation,
not incremental state mutation; startup/end and on-demand sync remain authoritative.
"""
from contextlib import contextmanager
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time

from .indexer import SUFFIXES
from .workspaces import decode

IGNORED = {"build", "node_modules", "data", "secrets", "credentials"}


def relevant(root, path):
    try:
        relative = Path(path).relative_to(root)
    except ValueError:
        return False
    if str(relative) in (".git/index", ".git/HEAD"):
        return True
    if not relative.parts or any(p.startswith(".") or p.lower() in IGNORED for p in relative.parts):
        return False
    # Git index events cover tracked renames/deletions and newly tracked files.
    return (not relative.suffix or relative.suffix.lower() in SUFFIXES) and relative.name.lower() not in ("opencode.json", "opencode.jsonc")


def sync_batch(worker, progress, names):
    """One bounded writer; progress counts only acknowledged source updates."""
    data = progress.begin(names)
    for name in names:
        last_write = 0.0
        def update(counts):
            nonlocal last_write
            data["repositories"][name] = {"state": "indexing", **counts}
            now = time.monotonic()
            if now - last_write >= 0.25 or counts["processed"] in (0, counts["total"]):
                progress.write(data)
                last_write = now
        try:
            result = worker.index(repository=name, on_progress=update)
            data["repositories"][name] = {"state": "ready", "processed": result["total"],
                                           **{k: result[k] for k in ("total", "changed", "unchanged", "removed")}}
        except Exception as exc:
            data["repositories"][name]["state"] = "failed"
            data["repositories"][name]["error"] = type(exc).__name__
            print("Index reconciliation failed", file=sys.stderr)
        progress.write(data)
    progress.finish(data)


def run():
    from watchfiles import watch
    from .worker_mcp import WorkerKnowledge
    from .intelligence import session_settings
    from .index_progress import Progress
    selection = decode(os.getenv("HARNESS_WORKSPACE"), Path.cwd())
    roots = [c.root for c in selection.checkouts]
    worker = WorkerKnowledge(selection.cwd, os.environ["HARNESS_URL"], os.environ["HARNESS_API_KEY"], selection=selection)
    progress = Progress(selection, worker.url)
    watching = bool(session_settings().get("watch_files"))
    interval = int(os.getenv("HARNESS_REFRESH_INTERVAL", "0"))
    names = {c.name for c in selection.checkouts}
    pending = set(names)
    condition = threading.Condition()
    stopped, ready = threading.Event(), threading.Event()
    errors = []

    def accept(_change, path):
        return any(relevant(root, path) for root in roots)

    def observe():
        # Consume events while the single writer performs the initial sync.
        # A dirty repo is queued once, even during a lengthy embedding pass.
        try:
            for changes in watch(*roots, watch_filter=accept, debounce=1000, step=150,
                                 rust_timeout=500, yield_on_timeout=True,
                                 stop_event=stopped, raise_interrupt=False):
                with condition:
                    pending.update(c.name for c in selection.checkouts
                                   if any(relevant(c.root, path) for _, path in changes))
                    condition.notify_all()
                ready.set()
        except Exception as exc:
            errors.append(type(exc).__name__)
        finally:
            if not stopped.is_set() and not errors:
                errors.append("watcher_exited")
            ready.set()
            with condition:
                condition.notify_all()

    observer = threading.Thread(target=observe, daemon=True) if watching else None
    if observer:
        observer.start()
        ready.wait()  # only this background process, not OpenCode, waits
    try:
        deadline = time.monotonic() + interval
        while True:
            with condition:
                while not pending and not errors:
                    if not watching and not interval:
                        return
                    delay = max(0, deadline - time.monotonic()) if interval else None
                    if delay == 0:
                        pending.update(names)
                        break
                    condition.wait(delay)
                if errors:
                    # A failed filesystem observer must not prevent initial
                    # ingestion. Keep periodic reconciliation where configured.
                    watching = False
                    errors.clear()
                    data = progress.read(check_owner=False)
                    data["watcher"] = "failed"
                    progress.write(data)
                    if not pending and not interval:
                        return
                    if not pending:
                        pending.update(names)
                batch = sorted(pending, key=lambda n: (n != selection.primary, n))
                pending.clear()
            sync_batch(worker, progress, batch)
            deadline = time.monotonic() + interval
    finally:
        stopped.set()
        if observer:
            observer.join(timeout=3)


@contextmanager
def owned_watcher(enabled):
    if not enabled:
        yield
        return
    from .index_progress import Progress
    from .verification import kill_group
    selection = decode(os.getenv("HARNESS_WORKSPACE"), Path.cwd())
    progress = Progress(selection, os.environ["HARNESS_URL"])
    progress.path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    # This lock is held for the exact owning agent lifetime. Attachments never
    # start another writer; stale records are not presented as active.
    with progress.lock:
        progress.queued()
        with progress.path.with_suffix(".log").open("w") as log:
            try:
                proc = subprocess.Popen([sys.executable, "-I", "-m", "modern_harness.cli", "_index_watch"],
                    stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)
            except OSError:
                data = progress.read(check_owner=False)
                data.update(state="failed", error="indexer_spawn_failed")
                progress.write(data)
                yield
                return
            ending = threading.Event()
            def monitor():
                code = proc.wait()
                if not ending.is_set():
                    data = progress.read(check_owner=False)
                    if code or data["state"] in ("queued", "indexing"):
                        data.update(state="failed", error="indexer_exited")
                        progress.write(data)
            observer = threading.Thread(target=monitor, daemon=True)
            observer.start()
            try:
                yield
            finally:
                ending.set()
                # A cancelled source update is reconciled on the next pass.
                if proc.poll() is None:
                    try:
                        os.killpg(proc.pid, signal.SIGTERM)
                        proc.wait(timeout=5)
                    except ProcessLookupError:
                        proc.wait()
                    except subprocess.TimeoutExpired:
                        kill_group(proc)
                observer.join()
                progress.interrupt()
