"""Owned, debounced repository change watcher. Events trigger reconciliation,
not incremental state mutation; startup/end and on-demand sync remain authoritative.
"""
from contextlib import contextmanager
import os
from pathlib import Path
import signal
import subprocess
import sys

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


def run():
    from watchfiles import watch
    from .worker_mcp import WorkerKnowledge
    selection = decode(os.getenv("HARNESS_WORKSPACE"), Path.cwd())
    roots = [c.root for c in selection.checkouts]
    worker = WorkerKnowledge(selection.cwd, os.environ["HARNESS_URL"], os.environ["HARNESS_API_KEY"], selection=selection)
    def accept(_change, path):
        return any(relevant(root, path) for root in roots)
    for changes in watch(*roots, watch_filter=accept, debounce=1000, step=150, raise_interrupt=False):
        changed = {c.name for c in selection.checkouts if any(relevant(c.root, path) for _, path in changes)}
        for name in sorted(changed):
            try:
                worker.index(repository=name)
            except Exception:
                # The durable journal and normal reconciliation repair on the
                # next event/query/session. Never log potentially private content.
                print("Index watcher reconciliation failed", file=sys.stderr)


@contextmanager
def owned_watcher(enabled):
    if not enabled:
        yield
        return
    from .repository import cache_dir
    from .verification import kill_group
    folder = cache_dir()
    folder.mkdir(parents=True, exist_ok=True)
    # No transcript, user text, or path dump in the agent console.
    with (folder / "index-watcher.log").open("w") as log:
        proc = subprocess.Popen([sys.executable, "-I", "-m", "modern_harness.cli", "_index_watch"],
            stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)
        try:
            yield
        finally:
            # Owned child: interrupted reconciliation is safe via source journal.
            try:
                os.killpg(proc.pid, signal.SIGTERM)
                proc.wait(timeout=5)
            except ProcessLookupError:
                proc.wait()
            except subprocess.TimeoutExpired:
                kill_group(proc)
