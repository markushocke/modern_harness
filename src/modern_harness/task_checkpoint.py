"""Untrusted, bounded source hints from the agent; never commands or raw chats."""
import json
import os
from pathlib import Path, PurePosixPath
import stat
import tempfile

from filelock import FileLock

from .code_graph import tracked
from .indexer import eligible_source

MAX_SOURCES = 24
MAX_BYTES = 64_000


def queue_path(cache, session_id):
    # The host selects the id. No paths or externally supplied file names.
    if len(session_id) != 32 or any(ch not in "0123456789abcdef" for ch in session_id):
        raise ValueError("Invalid managed checkpoint id")
    return Path(cache) / ("task-checkpoint-" + session_id + ".json")


def load(path):
    if not path.exists():
        return {}
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_BYTES:
            raise ValueError("Invalid checkpoint queue")
        payload = stream.read(MAX_BYTES + 1)
    if len(payload) > MAX_BYTES:
        raise ValueError("Checkpoint exceeds size limit")
    data = json.loads(payload)
    if not isinstance(data, dict) or any(not isinstance(k, str) or not isinstance(v, list) or
            any(not isinstance(x, str) for x in v) for k, v in data.items()):
        raise ValueError("Invalid checkpoint queue schema")
    if sum(len(v) for v in data.values()) > MAX_SOURCES:
        raise ValueError("Too many checkpoint sources")
    return data


def allowed(root, relative, tracked_paths):
    if not isinstance(relative, str) or len(relative) > 1024:
        return False
    path = PurePosixPath(relative)
    return (not path.is_absolute() and ".." not in path.parts and path.as_posix() == relative
            and relative in tracked_paths and eligible_source(root, root / relative))


def record(selection, path, repository, sources):
    checkout = selection.get(repository)
    if not 1 <= len(sources) <= 12:
        raise ValueError("Checkpoint requires 1..12 relative tracked sources")
    files = set(tracked(checkout.root))
    if not all(allowed(checkout.root, source, files) for source in sources):
        raise ValueError("Checkpoint sources must be eligible tracked paths in the selected checkout")
    with FileLock(str(path) + ".lock", timeout=10):
        data = load(path)
        data[checkout.name] = sorted(set(data.get(checkout.name, [])) | set(sources))
        if sum(len(v) for v in data.values()) > MAX_SOURCES:
            raise ValueError("Checkpoint source budget exhausted")
        encoded = json.dumps(data).encode()
        if len(encoded) > MAX_BYTES:
            raise ValueError("Checkpoint exceeds byte budget")
        fd, name = tempfile.mkstemp(prefix=".task-checkpoint-", dir=path.parent)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(encoded)
            os.replace(name, path)
        finally:
            Path(name).unlink(missing_ok=True)
    return {"indexed_source_hints": len(data[checkout.name]), "state": "queued for session-end learning"}


def validated_hints(selection, path):
    """Treat the sandbox-writable queue only as advisory, revalidate every source."""
    data = load(path)
    results = {}
    for repository, paths in data.items():
        checkout = selection.get(repository)
        files = set(tracked(checkout.root))
        if not all(allowed(checkout.root, relative, files) for relative in paths):
            raise ValueError("Checkpoint contains unapproved source")
        results[repository] = [str(checkout.root / relative) for relative in sorted(set(paths))]
    return results


def topic_path(cache, session_id):
    return queue_path(cache, session_id).with_name("research-" + session_id + ".json")


def load_topics(path, allowed):
    if not path.exists():
        return []
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError("Invalid research topic queue")
        blob = stream.read(4097)
    if len(blob) > 4096:
        raise ValueError("Research topic queue too large")
    topics = json.loads(blob)
    if not isinstance(topics, list) or any(not isinstance(t, str) or t not in allowed for t in topics):
        raise ValueError("Unapproved research topic")
    if len(topics) > len(allowed):
        raise ValueError("Topic queue exceeds configured catalogue")
    return sorted(set(topics))


def record_topic(path, allowed, topic):
    if topic not in allowed:
        raise ValueError("Select an operator-configured topic ID")
    with FileLock(str(path) + ".lock", timeout=10):
        topics = sorted(set(load_topics(path, allowed)) | {topic})
        fd, name = tempfile.mkstemp(prefix=".research-topic-", dir=path.parent)
        try:
            with os.fdopen(fd, "w") as stream:
                json.dump(topics, stream)
            os.replace(name, path)
        finally:
            Path(name).unlink(missing_ok=True)
    return {"topic": topic, "state": "queued for session-end broker research"}
