import importlib.util
import os
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

from modern_harness.embedding_cache import cache_path, prepare_cache
from modern_harness.worker_config import WorkerConfig
from modern_harness.worker_services import plan


def test_reuse_legacy_cache_once_with_internal_links(tmp_path):
    old = tmp_path / "fastembed_cache"
    old.mkdir()
    (old / "blobs").mkdir()
    (old / "blobs/weights").write_bytes(b"fixture weights")
    (old / "snapshot").mkdir()
    (old / "snapshot/model").symlink_to("../blobs/weights")
    new = tmp_path / "persistent"
    assert prepare_cache(str(new), legacy=old) == new
    assert (new / "snapshot/model").is_symlink()
    assert (new / "snapshot/model").read_bytes() == b"fixture weights"
    assert (old / "blobs/weights").exists()
    (old / "blobs/weights").write_bytes(b"legacy changed")
    assert prepare_cache(str(new), legacy=old) == new
    assert (new / "snapshot/model").read_bytes() == b"fixture weights"


def test_reject_unsafe_legacy_and_cache_path(tmp_path):
    old = tmp_path / "legacy"
    old.mkdir()
    (old / "escape").symlink_to(tmp_path / "outside")
    new = tmp_path / "persistent"
    prepare_cache(str(new), legacy=old)
    assert not list(new.iterdir())
    with pytest.raises(ValueError, match="absolute"):
        cache_path("relative")
    link = tmp_path / "link"
    link.symlink_to(new, target_is_directory=True)
    with pytest.raises(ValueError, match="symlink"):
        prepare_cache(str(link), legacy=old)


def test_native_fingerprint_and_embedding_use_same_cache(tmp_path, monkeypatch):
    folder = tmp_path / "persistent"
    monkeypatch.setenv("EMBED_CACHE_DIR", str(folder))
    monkeypatch.setenv("FASTEMBED_CACHE_PATH", str(tmp_path / "absent"))
    cfg = WorkerConfig.model_validate({
        "server": {"host": "storage.example.internal"}, "agent": {},
        "local_services": ["embedding"], "embedding": {"cache_dir": str(folder)}})
    service, = plan(cfg)
    assert service.env["EMBED_CACHE_DIR"] == str(folder)
    changed = cfg.model_copy(deep=True)
    changed.embedding.cache_dir = str(tmp_path / "other")
    assert plan(changed)[0].fingerprint != service.fingerprint
    calls = []
    missing = set()

    class Dense:
        def __init__(self, **kw):
            calls.append(("dense", kw))
            if "dense" in missing and kw["local_files_only"]:
                raise ValueError("fixture cache miss")
        def query_embed(self, texts):
            return iter([[1, 2, 3]])

    class Sparse:
        def __init__(self, **kw):
            calls.append(("sparse", kw))
        def query_embed(self, texts):
            return iter([SimpleNamespace(indices=[1], values=[1.0])])

    monkeypatch.setitem(sys.modules, "fastembed", SimpleNamespace(TextEmbedding=Dense, SparseTextEmbedding=Sparse))
    spec = importlib.util.spec_from_file_location("modern_harness._embedding_fixture",
                Path(__file__).parents[1] / "src/modern_harness/embedding.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.prepare(cfg.embedding.model, cfg.embedding.threads, cfg.embedding.cache_dir) == 3
    mod.model()
    mod.bm25()
    assert [kind for kind, _ in calls] == ["dense", "sparse", "dense", "sparse"]
    assert all(kw["cache_dir"] == str(folder) and kw["local_files_only"] for _, kw in calls)
    calls.clear()
    missing.add("dense")
    assert mod.prepare(cfg.embedding.model, cfg.embedding.threads, cfg.embedding.cache_dir) == 3
    assert [(kind, kw["local_files_only"]) for kind, kw in calls] == [("dense", True), ("dense", False), ("sparse", True)]


def test_cache_setting_does_not_invalidate_server_manifest(tmp_path):
    from modern_harness.deployment_model import Topology, load_topology
    from modern_harness.deployment_runtime import Controller
    root = Path(__file__).parents[1]
    normal, _ = load_topology(root / "deployments/harness.example.toml")
    data = normal.model_dump(mode="json")
    data["embedding"]["cache_dir"] = str(tmp_path / "new-cache")
    custom = Topology.model_validate(data)
    for host in ("compute", "storage"):
        before = Controller(normal, host=host, state=tmp_path, native=SimpleNamespace())
        after = Controller(custom, host=host, state=tmp_path, native=SimpleNamespace())
        assert before.revision == after.revision
