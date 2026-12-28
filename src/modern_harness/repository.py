"""Stable per-installation checkout identity; never read credentials from Git remotes."""
import os
import uuid
from pathlib import Path
from filelock import FileLock


def cache_dir() -> Path:
    return Path(os.getenv("HARNESS_CACHE_DIR", str(Path.home() / ".cache/modern-harness")))


def identity(root: Path, state: Path | None = None) -> dict:
    root = root.resolve()
    folder = state.parent if state else cache_dir()
    folder.mkdir(parents=True, exist_ok=True)
    file = folder / "client-id"
    with FileLock(str(file) + ".lock", timeout=60):
        if not file.exists():
            file.write_text(str(uuid.uuid4()))
        client = str(uuid.UUID(file.read_text().strip()))
    return {"repository_id": str(uuid.uuid5(uuid.NAMESPACE_URL, f"{client}:{root}")),
            "repository_name": root.name, "repository_root": str(root)}
