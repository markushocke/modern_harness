"""Worker-local progress for one approved workspace; no new server endpoint."""
import hashlib
import json
from pathlib import Path
import tempfile
import os
import time

from filelock import FileLock, Timeout

from .repository import cache_dir


class Progress:
    def __init__(self, selection, url, *, folder=None):
        self.selection = selection
        # The primary may differ when attaching to another approved checkout.
        # Index ownership is by the same checkout group and knowledge endpoint.
        key = hashlib.sha256(json.dumps([url.rstrip("/"), sorted(
            (c.name, str(c.root), c.access) for c in selection.checkouts)]).encode()).hexdigest()
        self.path = Path(folder or cache_dir()) / ("index-progress-" + key + ".json")
        self.lock = FileLock(str(self.path) + ".lock", timeout=0)

    def empty(self):
        return {"state": "not_started", "repositories": {
            c.name: {"state": "waiting", "processed": 0, "total": None, "changed": 0}
            for c in self.selection.checkouts}}

    def read(self, *, check_owner=True):
        try:
            data = json.loads(self.path.read_text())
        except FileNotFoundError:
            return self.empty()
        if check_owner and data["state"] in ("queued", "indexing"):
            # Never display a killed background process as progressing forever.
            try:
                with FileLock(str(self.path) + ".lock", timeout=0):
                    data["state"] = "interrupted"
            except Timeout:
                pass
        return data

    def write(self, data):
        self.path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        data["updated_at"] = time.time()
        fd, tmp = tempfile.mkstemp(dir=self.path.parent)
        try:
            with os.fdopen(fd, "w") as stream:
                json.dump(data, stream)
            os.replace(tmp, self.path)
        finally:
            Path(tmp).unlink(missing_ok=True)

    def queued(self):
        data = self.empty()
        data["state"] = "queued"
        self.write(data)

    def begin(self, names):
        data = self.read(check_owner=False)
        data["state"] = "indexing"
        for name in names:
            data["repositories"][name] = {"state": "waiting", "processed": 0, "total": None, "changed": 0}
        self.write(data)
        return data

    def finish(self, data):
        data["state"] = "ready" if all(r["state"] == "ready" for r in data["repositories"].values()) else "failed"
        self.write(data)

    def interrupt(self):
        data = self.read(check_owner=False)
        if data["state"] in ("queued", "indexing"):
            data["state"] = "interrupted"
            self.write(data)
