"""Cold, non-destructive backup of the pre-project Knowledge namespace.

The owner must first stop all out-of-band writers (including legacy MCP
clients). Admission fencing covers HTTP, not direct Qdrant/SQLite clients.
Archives are server-owned, never returned as model or tool context.
"""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
from threading import RLock
from uuid import uuid4

from fastapi import HTTPException

from .project_access import LOCK, database, legacy_gate, require_frozen, ACTIVE, LEGACY
from .project_namespace import legacy_memory_path

MIGRATION_LOCK = RLock()
COLLECTION = re.compile(r"knowledge_v2_[a-f0-9]{12}")


def backup_root():
    return legacy_memory_path().parent / "legacy-backups-v1"


def collections(db):
    return sorted(c.name for c in db.get_collections().collections if COLLECTION.fullmatch(c.name))


def sqlite_sources():
    memory = legacy_memory_path()
    return {"memory.sqlite": memory, "journal.sqlite": memory.with_suffix(".source-journal.db")}


def inventory():
    from .knowledge import Knowledge
    with closing(Knowledge().db) as db:
        counts = {name: db.count(name, exact=True).count for name in collections(db)}
    with LOCK:
        gate = legacy_gate()
        active = ACTIVE.get(LEGACY, 0)
    return {"collections": counts, "sqlite_present": sqlite_sources()["memory.sqlite"].is_file(),
            "journal_present": sqlite_sources()["journal.sqlite"].is_file(),
            **gate, "active_requests": active,
            "backup_verified": False, "legacy_access_retired": gate["state"] == "retired"}


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def write_json(path, value):
    with path.open("x", encoding="utf-8") as file:
        json.dump(value, file, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
        file.write("\n")


def sqlite_check(path):
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise RuntimeError("SQLite backup integrity check failed")


def copy_sqlite(source, destination):
    if source.is_symlink() or not source.is_file():
        raise RuntimeError("Unsafe or missing legacy SQLite source")
    with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)) as original:
        with closing(sqlite3.connect(destination)) as copy:
            original.backup(copy)
            if copy.execute("PRAGMA journal_mode=DELETE").fetchone()[0] != "delete":
                raise RuntimeError("SQLite backup did not become self-contained")
    sqlite_check(destination)


def dump_collection(db, name, folder):
    """Logical, paginated export with payload, dense/sparse vectors and config."""
    count = db.count(name, exact=True).count
    config = db.get_collection(name)
    write_json(folder / (name + ".config.json"), config.model_dump(mode="json"))
    seen = 0
    offset = None
    with (folder / (name + ".points.jsonl")).open("x", encoding="utf-8") as file:
        while True:
            records, next_offset = db.scroll(name, offset=offset, limit=128,
                                            with_payload=True, with_vectors=True)
            for record in records:
                file.write(json.dumps(record.model_dump(mode="json"), ensure_ascii=False,
                                      sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n")
                seen += 1
            if next_offset is None:
                break
            if next_offset == offset or not records or seen > count:
                raise RuntimeError("Invalid collection pagination")
            offset = next_offset
    if seen != count or db.count(name, exact=True).count != count:
        raise RuntimeError("Collection changed during cold backup")
    return count


def verify_files(folder, manifest):
    """Verify archive bytes and SQLite readability, not a Qdrant restore."""
    for name, metadata in manifest["files"].items():
        if Path(name).name != name or name == "manifest.json":
            raise ValueError("Invalid backup manifest path")
        path = folder / name
        if not path.is_file() or path.is_symlink() or path.stat().st_size != metadata["bytes"] or digest(path) != metadata["sha256"]:
            raise RuntimeError("Backup file integrity mismatch")
        if name.endswith(".sqlite"):
            sqlite_check(path)


def backup():
    from .knowledge import Knowledge
    with MIGRATION_LOCK:
        state = require_frozen()
        root = backup_root()
        root.mkdir(mode=0o700, exist_ok=True)
        if root.is_symlink() or root.resolve() != root.absolute():
            raise RuntimeError("Unsafe backup directory")
        if state["backup"]:
            path = root / state["backup"]
            manifest = json.loads((path / "manifest.json").read_text())
            verify_files(path, manifest)
            return manifest
        name = "legacy-" + uuid4().hex
        staging, final = root / (name + ".partial"), root / name
        staging.mkdir(mode=0o700)
        try:
            with closing(Knowledge().db) as db:
                names = collections(db)
                counts = {name: dump_collection(db, name, staging) for name in names}
                if collections(db) != names:
                    raise RuntimeError("Legacy collection inventory changed")
            for filename, source in sqlite_sources().items():
                if source.exists() or source.is_symlink():
                    copy_sqlite(source, staging / filename)
                elif any(Path(str(source) + suffix).exists() for suffix in ("-wal", "-shm", "-journal")):
                    raise RuntimeError("Orphan legacy SQLite sidecar; manual recovery required")
            manifest = {"schema": 1, "backup": name, "collections": counts, "files": {
                p.name: {"bytes": p.stat().st_size, "sha256": digest(p)} for p in sorted(staging.iterdir())},
                "files_verified": True, "restore_verified": False, "purge_performed": False}
            verify_files(staging, manifest)
            write_json(staging / "manifest.json", manifest)
            # Publish only a complete archive. No raw knowledge is returned.
            for path in staging.iterdir():
                os.chmod(path, 0o600)
                with path.open("rb") as file:
                    os.fsync(file.fileno())
            fd = os.open(staging, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
            staging.rename(final)
            fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
            with LOCK, database() as db:
                db.execute("UPDATE legacy_gate SET backup=? WHERE id=1 AND state='frozen'", (name,))
            return manifest
        finally:
            if staging.exists():
                shutil.rmtree(staging)


def thaw():
    """Explicit abort: keep archives, invalidate the current backup receipt."""
    with MIGRATION_LOCK, LOCK, database() as db:
        state = db.execute("SELECT state FROM legacy_gate WHERE id=1").fetchone()[0]
        if state != "frozen" or ACTIVE.get(LEGACY):
            raise HTTPException(409, "Only a drained, frozen legacy namespace can be reopened")
        db.execute("UPDATE legacy_gate SET state='open',backup=NULL WHERE id=1")
    return {"state": "open", "backup": None, "purge_performed": False}


def _same_vector(a, b):
    # Cosine collections normalize dense values during upsert; a second
    # normalization may change float32 rounding but not the indexed direction.
    import math
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_same_vector(a[k], b[k]) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_same_vector(x, y) for x, y in zip(a, b))
    if type(a) is float and type(b) is float:
        return math.isclose(a, b, rel_tol=1e-6, abs_tol=1e-7)
    return type(a) is type(b) and a == b


def restore_check(archive, output):
    """Rehearse the logical restore in a new local on-disk Qdrant.

    No remote endpoint or live deployment is accepted. Builds an independent
    local copy and verifies exact IDs, payloads, counts and vector values.
    Embedded Qdrant is not equivalent to the production server's index engine.
    """
    from qdrant_client import QdrantClient, models
    archive, output = Path(archive).resolve(strict=True), Path(output).resolve()
    if output.is_relative_to(archive) or archive.is_relative_to(output):
        raise ValueError("Restore output must be separate from the backup")
    if not archive.is_dir():
        raise ValueError("Archive directory required")
    manifest = json.loads((archive / "manifest.json").read_text())
    if manifest.get("schema") != 1 or not re.fullmatch(r"legacy-[a-f0-9]{32}", manifest["backup"]):
        raise ValueError("Unexpected legacy backup manifest")
    names = manifest["collections"]
    if any(not COLLECTION.fullmatch(name) or type(count) is not int or count < 0 for name, count in names.items()):
        raise ValueError("Invalid collection manifest")
    required = {name + suffix for name in names for suffix in (".config.json", ".points.jsonl")}
    optional = set(sqlite_sources())
    if not required <= set(manifest["files"]) <= required | optional:
        raise ValueError("Unexpected legacy backup files")
    verify_files(archive, manifest)
    output.mkdir(mode=0o700, exist_ok=False)
    for name in optional & set(manifest["files"]):
        shutil.copyfile(archive / name, output / name)
        os.chmod(output / name, 0o600)
        sqlite_check(output / name)
        if digest(output / name) != manifest["files"][name]["sha256"]:
            raise RuntimeError("SQLite restoration differs")
    with closing(QdrantClient(path=str(output / "qdrant"))) as db:
        for name, expected in names.items():
            config = models.CollectionInfo.model_validate_json((archive / (name + ".config.json")).read_text())
            params = config.config.params
            db.create_collection(name, vectors_config=params.vectors, sparse_vectors_config=params.sparse_vectors)
            count = 0

            def check_batch(records):
                # Prevent a duplicate point from hiding a missing point:
                # final exact count must match the complete exported count.
                points = [models.PointStruct(id=r.id, payload=r.payload, vector=r.vector) for r in records]
                db.upsert(name, points, wait=True)
                restored = {str(r.id): r for r in db.retrieve(name, ids=[r.id for r in records],
                                                               with_payload=True, with_vectors=True)}
                for record in records:
                    other = restored.get(str(record.id))
                    if (other is None or record.payload != other.payload or
                            not _same_vector(record.model_dump(mode="json")["vector"],
                                             other.model_dump(mode="json")["vector"])):
                        raise RuntimeError("Restored Qdrant point differs")

            with (archive / (name + ".points.jsonl")).open(encoding="utf-8") as file:
                batch = []
                for line in file:
                    record = models.Record.model_validate_json(line)
                    if record.shard_key is not None:
                        raise ValueError("Custom-sharded collections require native restore")
                    batch.append(record)
                    count += 1
                    if len(batch) == 128:
                        check_batch(batch)
                        batch = []
                if batch:
                    check_batch(batch)
            if count != expected or db.count(name, exact=True).count != expected:
                raise RuntimeError("Restored Qdrant count differs")
    # Verify original archive again to guard against accidental mutation.
    verify_files(archive, manifest)
    receipt = {"schema": 1, "backup": manifest["backup"], "manifest_sha256": digest(archive / "manifest.json"),
               "collections": names, "logical_restore_verified": True,
               "production_restore_verified": False, "purge_performed": False}
    write_json(output / "restore-receipt.json", receipt)
    return receipt
