"""Shared incremental repository synchronization for the CLI and local MCP."""
import json
from pathlib import Path
from collections.abc import Callable

import httpx
from filelock import FileLock

from .indexer import snapshots, fragments
from .repository import cache_dir, identity


def sync_repository(
    client: httpx.Client,
    root: Path,
    *,
    force: bool = False,
    state: Path | None = None,
    on_change: Callable[[str], None] | None = None,
) -> dict:
    root = root.resolve()
    if not root.is_dir():
        raise ValueError("Index requires a directory")
    state = state or cache_dir() / "index.json"
    repo = identity(root, state)
    state.parent.mkdir(parents=True, exist_ok=True)
    # Share the existing CLI manifest. Serialize readers/writers across local
    # OpenCode sessions and CLI processes, including different repositories.
    with FileLock(str(state) + ".lock", timeout=600):
        data = json.loads(state.read_text()) if state.exists() else {}
        info = client.get("/knowledge/info")
        info.raise_for_status()
        collection = info.json()["collection"]
        namespace = str(client.base_url).rstrip("/") + "|" + collection + "|" + repo["repository_id"]
        previous = data.get(namespace, {})
        current = {}
        changed = 0
        for source, digest, text in snapshots(root):
            current[source] = digest
            if force or previous.get(source) != digest:
                client.put("/knowledge/source", json={
                    "source": source,
                    "metadata": {**repo, "relative_path": str(Path(source).relative_to(root)), "digest": digest},
                    "fragments": [fragment.model_dump() for fragment in fragments(source, text)],
                }).raise_for_status()
                changed += 1
                if on_change is not None:
                    on_change(source)
        removed = previous.keys() - current.keys()
        for source in sorted(removed):
            client.put("/knowledge/source", json={
                "source": source, "fragments": [],
                "metadata": {**repo, "relative_path": str(Path(source).relative_to(root)), "digest": previous[source]},
            }).raise_for_status()
        # Do not advance the manifest after a partially failed sync.
        data[namespace] = current
        tmp = state.with_suffix(".tmp")
        tmp.write_text(json.dumps(data))
        tmp.replace(state)
        return {
            "repository": str(root),
            **repo,
            "collection": collection,
            "changed": changed,
            "removed": len(removed),
            "unchanged": len(current) - changed,
            "total": len(current),
        }
