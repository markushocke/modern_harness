"""Shared incremental synchronization; the server catalogue is authoritative."""
import json
from pathlib import Path
from collections.abc import Callable

import httpx
from filelock import FileLock

from .indexer import snapshots, fragments, source_paths
from .repository import cache_dir, identity


def sync_repository(client: httpx.Client, root: Path, *, force: bool = False, state: Path | None = None,
                    on_change: Callable[[str], None] | None = None,
                    on_progress: Callable[[dict], None] | None = None) -> dict:
    root = root.resolve()
    if not root.is_dir():
        raise ValueError("Index requires a directory")
    state = state or cache_dir() / "index.json"
    repo = identity(root, state)
    state.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(str(state) + ".lock", timeout=600):
        data = json.loads(state.read_text()) if state.exists() else {}
        info = client.get("/knowledge/info")
        info.raise_for_status()
        collection = info.json()["collection"]
        namespace = str(client.base_url).rstrip("/") + "|" + collection + "|" + repo["repository_id"]
        previous = data.get(namespace, {})
        response = client.get("/knowledge/sync-state", params={"repository_id": repo["repository_id"]})
        response.raise_for_status()
        catalogue = response.json()
        if catalogue["collection"] != collection or catalogue["repository_id"] != repo["repository_id"]:
            raise ValueError("Knowledge synchronization scope changed")
        remote = {}
        for row in catalogue["sources"]:
            source = row["source"]
            if source in remote or not isinstance(source, str):
                raise ValueError("Invalid server source catalogue")
            remote[source] = row
        current = {}
        changed = repaired = 0
        paths = source_paths(root)
        def progress(total=None, removed=0):
            if on_progress is not None:
                on_progress({"total": len(paths) if total is None else total, "processed": len(current),
                             "changed": changed, "unchanged": len(current) - changed, "removed": removed})
        progress()
        for source, digest, text in snapshots(root, paths=paths):
            old = previous.get(source, {})
            # A missing, mixed or partial source is repaired even when local
            # bytes match. Upgrade digest-only manifests without re-embedding
            # rows whose digest and actual fragment count still agree.
            cached = isinstance(old, dict) and old.get("digest") == digest and type(old.get("fragments")) is int
            stored = remote.get(source)
            matches = cached and (
                (old["fragments"] == 0 and stored is None) or
                (stored is not None and stored.get("consistent") is True
                 and stored.get("digest") == digest and stored.get("fragments") == old["fragments"]))
            if not force and matches:
                current[source] = old
                progress()
                continue
            batch = [fragment.model_dump() for fragment in fragments(source, text)]
            if not force and old == digest and (
                    (not batch and stored is None) or
                    (stored is not None and stored.get("consistent") is True
                     and stored.get("digest") == digest and stored.get("fragments") == len(batch))):
                current[source] = {"digest": digest, "fragments": len(batch)}
                progress()
                continue
            client.put("/knowledge/source", json={
                "source": source, "metadata": {**repo, "relative_path": str(Path(source).relative_to(root)), "digest": digest},
                "fragments": batch,
            }).raise_for_status()
            current[source] = {"digest": digest, "fragments": len(batch)}
            changed += 1
            repaired += int(cached and not matches)
            progress()
            if on_change is not None:
                on_change(source)
        # Reconcile only the authoritative local checkout scope. A recovered
        # server orphan under this root is removed even if a manifest write
        # was interrupted. Foreign paths and other scope IDs are never touched.
        removed = set()
        for source in set(previous) | set(remote):
            path = Path(source)
            if source in current or not path.is_absolute() or not path.is_relative_to(root) or ".." in path.parts:
                continue
            old = previous.get(source)
            digest = remote.get(source, {}).get("digest") or (old.get("digest") if isinstance(old, dict) else old)
            if not isinstance(digest, str) or len(digest) != 64:
                raise ValueError("Invalid retired source digest")
            client.put("/knowledge/source", json={
                "source": source, "fragments": [],
                "metadata": {**repo, "relative_path": str(path.relative_to(root)), "digest": digest},
            }).raise_for_status()
            removed.add(source)
        data[namespace] = current
        tmp = state.with_suffix(".tmp")
        tmp.write_text(json.dumps(data))
        tmp.replace(state)
        progress(total=len(current), removed=len(removed))
        return {"repository": str(root), **repo, "collection": collection,
                "changed": changed, "repaired": repaired, "removed": len(removed),
                "unchanged": len(current) - changed, "total": len(current)}
