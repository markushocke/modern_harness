from datetime import datetime, timezone
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys

import httpx
import pytest

from modern_harness.worker_config import WorkerConfig
from modern_harness.workspaces import single
from modern_harness import lifecycle
from modern_harness.task_checkpoint import queue_path, record, validated_hints
from modern_harness.lifecycle_config import GraphBuildSpec
from modern_harness.graph_build import build_inside, checked_tools
from modern_harness.research import PublicDocument
from modern_harness.lifecycle_research import refresh


def checkout(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    (root / "a.cpp").write_text("int a;\n")
    (root / "b.cpp").write_text("int b;\n")
    (root / "opencode.jsonc").write_text("{}")
    subprocess.run(["git", "-C", str(root), "add", "."], check=True)
    return single(root)


def config(root, **settings):
    return WorkerConfig.model_validate({
        "server": {"host": "nas.example.internal"}, "agent": {},
        "intelligence": {"lifecycle": {"enabled": True, **settings}}
    })


def test_lifecycle_enables_retrieval_and_detects_changes(tmp_path):
    selection = checkout(tmp_path)
    cfg = config(selection.cwd)
    assert cfg.intelligence.auto_index and cfg.intelligence.task_context and cfg.intelligence.learning
    assert cfg.intelligence.refresh_interval_seconds == 60
    before = lifecycle.source_fingerprints(selection)
    assert len(before[selection.primary]) == 2  # local agent configuration excluded
    (selection.cwd / "a.cpp").write_text("int changed;\n")
    (selection.cwd / "b.cpp").unlink()
    (selection.cwd / "untracked.cpp").write_text("untracked")
    changes = lifecycle.changed_sources(before, lifecycle.source_fingerprints(selection))
    assert changes == {selection.primary: {"changed": [str(selection.cwd / "a.cpp")], "removed": 1}}


def test_managed_session_sequence_and_validation_failure(tmp_path, monkeypatch):
    selection = checkout(tmp_path)
    cfg = config(selection.cwd, projects=[{
        "root": str(selection.cwd),
        "verification": {"test": ["ctest", "--output-junit", "{junit}"]}
    }])
    folder = tmp_path / "reports"
    events = []
    cache = tmp_path / "cache"
    cache.mkdir()
    monkeypatch.setattr(lifecycle, "state_dir", lambda: tmp_path / "state")
    monkeypatch.setattr(lifecycle, "managed_cache", lambda: cache)
    monkeypatch.setattr(lifecycle, "validate_launch", lambda *a, **k: None)
    def launch(cfg, path, selected, **kw):
        if kw.get("refresh_only"):
            events.append("sync")
        else:
            assert kw.get("checkpoint_id")
            events.append("agent")
            (selected.cwd / "a.cpp").write_text("int changed;\n")
        return 0
    monkeypatch.setattr(lifecycle, "launch", launch)
    def verify(*a, **kw):
        events.append("verify")
        return {"verified": False, "inputs_unchanged": True, "report_file": "fixture",
                "execution": {"junit": {"tests": 1, "failures": 1}}}
    monkeypatch.setattr("modern_harness.verification.verify", verify)
    def learn(cfg, sel, changes):
        events.append("learn")
        assert changes[sel.primary]["changed"] == [str(sel.cwd / "a.cpp")]
        return {"stored": []}
    monkeypatch.setattr(lifecycle, "learn_changed", learn)
    code = lifecycle.run_locked(cfg, tmp_path / "worker.toml", selection, folder,
                                start_services=lambda: events.append("services"))
    assert code == 1
    assert events == ["services", "agent", "verify", "sync", "learn"]
    report = lifecycle.latest_report(selection, folder)
    assert report["state"] == "completed" and report["exit_code"] == 1
    assert not report["stages"]["verification"]["result"]["verified"]
    assert report["outcome"]["verification"] == "failed"
    assert lifecycle.history(selection, folder)["summary"]["failed_verifications"] == 1


def test_read_only_task_checkpoint_and_untrusted_queue(tmp_path, monkeypatch):
    selection = checkout(tmp_path)
    cache = tmp_path / "cache"
    cache.mkdir()
    path = queue_path(cache, "a" * 32)
    assert record(selection, path, None, ["a.cpp"])["indexed_source_hints"] == 1
    assert validated_hints(selection, path) == {selection.primary: [str(selection.cwd / "a.cpp")]}
    with pytest.raises(ValueError):
        record(selection, path, None, ["../outside"])
    path.write_text(json.dumps({selection.primary: ["../outside"]}))
    with pytest.raises(ValueError):
        validated_hints(selection, path)
    path.unlink()
    monkeypatch.setattr(lifecycle, "managed_cache", lambda: cache)
    monkeypatch.setattr(lifecycle, "validate_launch", lambda *a, **k: None)
    def launch(cfg, path, selected, **kw):
        if not kw.get("refresh_only"):
            record(selection, queue_path(cache, kw["checkpoint_id"]), None, ["b.cpp"])
        return 0
    monkeypatch.setattr(lifecycle, "launch", launch)
    learned = []
    monkeypatch.setattr(lifecycle, "learn_changed", lambda cfg, sel, changes: learned.extend(changes[sel.primary]["changed"]) or {"stored": []})
    assert lifecycle.run_locked(config(selection.cwd), tmp_path / "worker.toml", selection, tmp_path / "reports") == 0
    assert learned == [str(selection.cwd / "b.cpp")]
    assert not list(cache.glob("task-checkpoint-*.json"))


def test_final_sync_failure_blocks_learning(tmp_path, monkeypatch):
    selection = checkout(tmp_path)
    cache = tmp_path / "cache"
    cache.mkdir()
    monkeypatch.setattr(lifecycle, "managed_cache", lambda: cache)
    monkeypatch.setattr(lifecycle, "validate_launch", lambda *a, **kw: None)
    def launch(cfg, path, selected, **kw):
        if kw.get("refresh_only"):
            return 9
        (selection.cwd / "a.cpp").write_text("int new_value;")
        return 0
    monkeypatch.setattr(lifecycle, "launch", launch)
    monkeypatch.setattr(lifecycle, "learn_changed", lambda *a: pytest.fail("No extraction from stale evidence"))
    folder = tmp_path / "reports"
    assert lifecycle.run_locked(config(selection.cwd), tmp_path / "worker.toml", selection, folder) == 1
    assert lifecycle.latest_report(selection, folder)["stages"]["learning"]["status"] == "skipped"


def test_pinned_graph_generation_uses_fresh_artifact(tmp_path):
    selection = checkout(tmp_path)
    producer = tmp_path / "producer"
    converter = tmp_path / "converter"
    producer.write_text(f"#!{sys.executable}\nimport pathlib,sys\npathlib.Path(sys.argv[1]).write_text('fixture')\n")
    converter.write_text(f"#!{sys.executable}\nimport pathlib,sys\nassert sys.argv[1:3] == ['print','--json']\nassert pathlib.Path(sys.argv[3]).read_text() == 'fixture'\nprint('{{}}')\n")
    for path in (producer, converter):
        path.chmod(0o700)
    def digest(path):
        return hashlib.sha256(path.read_bytes()).hexdigest()
    spec = GraphBuildSpec(producer=str(producer), producer_sha256=digest(producer),
                          converter=str(converter), converter_sha256=digest(converter),
                          producer_args=["{index}"], timeout_seconds=5)
    output = io.BytesIO()
    build_inside(spec, selection, output)
    assert json.loads(output.getvalue()) == {}
    assert not list(selection.cwd.glob(".harness-scip-*"))
    producer.write_text("changed")
    with pytest.raises(ValueError, match="hash mismatch"):
        checked_tools(spec, selection)


def test_curated_research_coalesced_and_separate_credentials(tmp_path, monkeypatch):
    selection = checkout(tmp_path)
    cfg = config(selection.cwd, research={"broker": "http://broker.example.internal:8002",
                          "sources": [{"url": "https://example.org/doc", "license": "operator-reviewed"}]})
    monkeypatch.setenv("HARNESS_RESEARCH_KEY", "synthetic-research-key")
    monkeypatch.setenv("HARNESS_API_KEY", "synthetic-harness-key")
    doc = PublicDocument(requested_url="https://example.org/doc", canonical_url="https://example.org/doc",
                         retrieved_at=datetime.now(timezone.utc), content_type="text/plain",
                         raw_sha256="b"*64, text_sha256=hashlib.sha256(b"Document").hexdigest(),
                         text="Document")
    calls = []
    def broker(req):
        calls.append("broker")
        assert req.headers["authorization"] == "Bearer synthetic-research-key"
        assert json.loads(req.content) == {"url": "https://example.org/doc"}
        return httpx.Response(200, json=doc.model_dump(mode="json"))
    def knowledge(req):
        calls.append("knowledge")
        assert req.headers["authorization"] == "Bearer synthetic-harness-key"
        assert json.loads(req.content)["metadata"]["public_source"]["license_note"] == "operator-reviewed"
        return httpx.Response(200, json={"ok": True})
    options = dict(broker_transport=httpx.MockTransport(broker), knowledge_transport=httpx.MockTransport(knowledge), clock=lambda: 100000)
    assert refresh(cfg, tmp_path / "reports", **options)["refreshed"] == 1
    assert refresh(cfg, tmp_path / "reports", **options)["unchanged"] == 1
    assert calls == ["broker", "knowledge"]
    doc.canonical_url = "https://unapproved.example.org/doc"
    assert refresh(cfg, tmp_path / "another", **options)["failed"] == 1
    assert calls[-1] == "broker"


def test_research_topic_query_and_url_policy(tmp_path, monkeypatch):
    from modern_harness.lifecycle_research import approved_policy
    from modern_harness.task_checkpoint import topic_path, load_topics, record_topic
    selection = checkout(tmp_path)
    cfg = config(selection.cwd, research={"broker": "http://broker.example.internal:8002", "topics": [{
        "id": "coroutines", "query": "C++ coroutine documentation",
        "allowed": [{"url": "https://example.org/docs/", "license": "operator-reviewed"}],
    }]})
    topic = cfg.intelligence.lifecycle.research.topics[0]
    assert approved_policy("https://example.org/docs/page", topic.allowed)
    for url in ("https://example.org/docspoison/page", "https://other.example.org/docs/page",
                "https://example.org/docs/%2e%2e/private", "https://example.org/docs/p?token=x"):
        assert not approved_policy(url, topic.allowed)
    path = topic_path(tmp_path, "b" * 32)
    assert record_topic(path, ["coroutines"], "coroutines")["topic"] == "coroutines"
    with pytest.raises(ValueError):
        record_topic(path, ["coroutines"], "private query")
    assert load_topics(path, {"coroutines"}) == ["coroutines"]
    monkeypatch.setenv("HARNESS_RESEARCH_KEY", "synthetic-broker-test-key")
    monkeypatch.setenv("HARNESS_API_KEY", "synthetic-knowledge-key")
    visited = []
    accepted = "https://example.org/docs/page"
    def broker(req):
        data = json.loads(req.content)
        visited.append(data)
        if req.url.path == "/search":
            assert data == {"query": "C++ coroutine documentation"}
            return httpx.Response(200, json={"results": [{"url": "https://other.example.org/docs/page"}, {"url": accepted}]})
        assert data == {"url": accepted}
        return httpx.Response(200, json={"requested_url": accepted, "canonical_url": accepted,
              "retrieved_at": datetime.now(timezone.utc).isoformat(), "content_type": "text/plain",
              "raw_sha256": "a"*64, "text_sha256": hashlib.sha256(b"public doc").hexdigest(),
              "text": "public doc", "truncated": False})
    def knowledge(req):
        assert json.loads(req.content)["source"] == accepted
        return httpx.Response(200, json={"ok": True})
    options = dict(broker_transport=httpx.MockTransport(broker), knowledge_transport=httpx.MockTransport(knowledge))
    assert refresh(cfg, tmp_path / "research", **options)["refreshed"] == 0
    assert not visited
    result = refresh(cfg, tmp_path / "research", requested_topics=["coroutines"], **options)
    assert result["topics"]["coroutines"]["imported"] == 1
    assert len(visited) == 2
    assert refresh(cfg, tmp_path / "research", requested_topics=["coroutines"], **options)["topics"]["coroutines"]["status"] == "current"
    assert len(visited) == 2


def test_lifecycle_mcp_catalogue_and_queue(tmp_path):
    import asyncio
    from modern_harness.worker_mcp import WorkerKnowledge, build_mcp, TOOLS
    from modern_harness.task_checkpoint import topic_path, load_topics
    selection = checkout(tmp_path)
    cache = tmp_path / "cache"
    cache.mkdir()
    cp = queue_path(cache, "c" * 32)
    tp = topic_path(cache, "c" * 32)
    worker = WorkerKnowledge(selection.cwd, "http://example.test", "key", state=cache / "index.json", selection=selection)
    mcp = build_mcp(worker, task_context=True, learning=True, public_research=True, checkpoint=cp,
                    topic_queue=tp, topic_ids=["cpp"])
    names = {tool.name for tool in asyncio.run(mcp.list_tools())}
    assert names == TOOLS | {"context_for_task", "approved_lessons", "search_public_research", "prepare_task",
                              "checkpoint_task", "list_public_research_topics", "request_public_topic"}
    asyncio.run(mcp.call_tool("checkpoint_task", {"sources": ["a.cpp"]}))
    asyncio.run(mcp.call_tool("request_public_topic", {"topic": "cpp"}))
    assert validated_hints(selection, cp)[selection.primary] == [str(selection.cwd / "a.cpp")]
    assert load_topics(tp, {"cpp"}) == ["cpp"]


def test_source_restricted_extraction_refuses_other_sources(tmp_path):
    from modern_harness.learning_extract import evidence_pool
    class Worker:
        def scope(self):
            return "a" * 36
        def read(self, *args, **kwargs):
            return [{"repository_id": self.scope(), "source": "not-requested.cpp"}]
    with pytest.raises(ValueError, match="outside explicit"):
        evidence_pool(Worker(), "focus", sources=["wanted.cpp"])


def test_graph_build_sandbox_never_grants_network_or_cache(tmp_path, monkeypatch):
    from modern_harness.worker_agent import sandbox_command
    selection = checkout(tmp_path)
    monkeypatch.setattr("modern_harness.worker_agent.executable", lambda name: "/usr/bin/" + name)
    monkeypatch.setattr("modern_harness.worker_agent.managed_cache", lambda: tmp_path / "cache")
    argv = sandbox_command(config(selection.cwd), selection, tmp_path / "spec",
                           canary_path=tmp_path / "socket", graph_build=True, graph_tools=("/opt/example/scip",))
    assert "--block-net" in argv and "--allow-domain" not in argv
    assert "--allow-unix-socket" not in argv and str(tmp_path / "cache") not in argv
    assert argv[-2:] == ["_graph_build", str(tmp_path / "spec/graph-build.json")]
    assert "/opt/example/scip" in [argv[i+1] for i, item in enumerate(argv) if item == "--read-file"]


def test_managed_lock_refuses_second_session(tmp_path, monkeypatch):
    monkeypatch.setattr(lifecycle, "state_dir", lambda: tmp_path / "state")
    with lifecycle.session_lock():
        with pytest.raises(RuntimeError, match="Another managed lifecycle"):
            with lifecycle.session_lock():
                pytest.fail("Second session acquired worker lock")
    with lifecycle.session_lock():
        pass


def test_non_indexed_tracked_change_triggers_verification(tmp_path, monkeypatch):
    selection = checkout(tmp_path)
    (selection.cwd / "script.sh").write_text("echo old\n")
    subprocess.run(["git", "-C", str(selection.cwd), "add", "script.sh"], check=True)
    cfg = config(selection.cwd, learn_on_exit=False, projects=[{"root": str(selection.cwd),
                          "verification": {"test": ["ctest", "--output-junit", "{junit}"]}}])
    cache = tmp_path / "cache"
    cache.mkdir()
    monkeypatch.setattr(lifecycle, "managed_cache", lambda: cache)
    monkeypatch.setattr(lifecycle, "validate_launch", lambda *a, **k: None)
    def launch(cfg, path, selected, **kw):
        if not kw.get("refresh_only"):
            (selection.cwd / "script.sh").write_text("echo changed\n")
        return 0
    monkeypatch.setattr(lifecycle, "launch", launch)
    called = []
    def verify(*a, **k):
        called.append(True)
        return {"verified": True, "inputs_unchanged": True, "report_file": "fixture",
                "execution": {"junit": {"tests": 1}}}
    monkeypatch.setattr("modern_harness.verification.verify", verify)
    folder = tmp_path / "reports"
    assert lifecycle.run_locked(cfg, tmp_path / "worker.toml", selection, folder) == 0
    assert called == [True]
    assert lifecycle.latest_report(selection, folder)["stages"]["detect_build_inputs"]["result"]["changed"]


def test_retry_only_previously_authorized_outcomes(tmp_path, monkeypatch):
    from modern_harness.outcomes import Outcome
    from uuid import uuid4
    selection = checkout(tmp_path)
    folder = tmp_path / "reports"
    folder.mkdir()
    rid = str(uuid4())
    ids = []
    for authorized in (True, False):
        item = Outcome(session_id=uuid4(), primary=rid, repositories=[rid],
            completed_at=datetime.now(timezone.utc), state="completed", exit_code=0,
            changed_sources=0, removed_sources=0, verification="not_run")
        data = {"selection_id": lifecycle.selected_id(selection), "outcome": item.model_dump(mode="json"),
                "stages": {"publish_outcome": {"status": "failed"}} if authorized else {}}
        file = folder / (item.session_id.hex + ".json")
        file.write_text(json.dumps(data))
        if authorized:
            ids.append(item.session_id)
    published = []
    monkeypatch.setattr(lifecycle, "publish_outcome", lambda cfg, outcome: published.append(outcome.session_id) or {"ok": True})
    assert lifecycle.retry_outcomes(config(selection.cwd), selection, folder) == {"attempted": 1, "failed": 0}
    assert published == ids
    assert lifecycle.retry_outcomes(config(selection.cwd), selection, folder)["attempted"] == 0
