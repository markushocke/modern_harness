import asyncio
import json
import sqlite3

import pytest

from modern_harness.session_memory import (
    SessionMemorySpec, SessionMemoryConfig, RecallCase, maintain, MemoryReader,
    build_mcp, evaluate, safe_id, scope_root, environment, digest,
)
from modern_harness.workspaces import Checkout, Selection
from modern_harness.index_watch import relevant


def test_local_memory_is_scoped_append_only_and_bounded(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    workspace = tmp_path / "repo"
    workspace.mkdir()
    selection = Selection("repo", (Checkout("repo", workspace, "write"),))
    different = Selection("other", (Checkout("other", tmp_path / "other", "write"),))
    root = scope_root(selection)
    assert root != scope_root(different)
    for folder in ("opencode-data/opencode", "turns", "home", "funes/memory/chunks.lance"):
        (root / folder).mkdir(parents=True)
    exe = tmp_path / "funes"
    exe.write_text("fixture")
    spec = SessionMemorySpec(allow_local_transcripts=True, executable=str(exe),
        executable_sha256=digest(exe), version="1.14.0", model_cache=str(tmp_path / "models"))
    data = SessionMemoryConfig(spec=spec, root=str(root), workspace=selection.encode())
    db = sqlite3.connect(root / "opencode-data/opencode/opencode.db")
    db.executescript("CREATE TABLE session_v2(id TEXT, directory TEXT, time_created INTEGER);"
        "CREATE TABLE session_message(id TEXT, session_id TEXT, type TEXT, time_created INTEGER, seq INTEGER, data TEXT);")
    db.executemany("INSERT INTO session_v2 VALUES(?,?,?)",
                   [("ours", str(workspace), 1), ("foreign", str(tmp_path/"other"), 2)])
    def insert(mid, sid, role, seq, body):
        db.execute("INSERT INTO session_message VALUES(?,?,?,?,?,?)",
                   (mid, sid, role, 1700000000000, seq, json.dumps(body)))
        db.commit()
    insert("a", "ours", "user", 1, {"text": "Remember cancellation."})
    insert("b", "ours", "assistant", 2, {"content":[
        {"type":"text","text":"Use a stop token."},
        {"type":"tool","text":"tool-private"},
        {"type":"reasoning","text":"reasoning-private"},
        {"type":"text","text":"api_key=never-export"}]})
    insert("c", "foreign", "user", 1, {"text":"foreign-private"})
    calls = []
    def run(data, argv, **kwargs):
        calls.append(argv)
        return ""
    stats = maintain(data, selection, run=run)
    assert stats == {"sessions":1,"new_turns":2,"edited_sessions":0,"truncated":False,"status":"ok"}
    path = root / "turns" / (safe_id("ours") + ".funes.jsonl")
    body = path.read_text()
    assert "Remember cancellation" in body and "Use a stop token" in body
    assert all(term not in body for term in ("tool-private","reasoning-private","never-export","foreign-private"))
    assert [a[:2] for a in calls] == [["index","--check"],["index",str(path)]]
    assert maintain(data, selection, run=run)["new_turns"] == 0
    assert len(calls) == 2
    insert("d", "ours", "user", 3, {"text":"Next step."})
    assert maintain(data, selection, run=run)["new_turns"] == 1
    assert [json.loads(x)["seq"] for x in path.read_text().splitlines()] == [0,1,2]
    db.execute("UPDATE session_message SET data=? WHERE id='a'", (json.dumps({"text":"edited"}),))
    db.commit()
    assert maintain(data, selection, run=run)["status"] == "partial"
    assert "edited" not in path.read_text()
    db.close()
    monkeypatch.setenv("HARNESS_API_KEY", "not-forwarded")
    assert "HARNESS_API_KEY" not in environment(data)
    assert environment(data)["HF_HUB_OFFLINE"] == "1"
    def recall(data, argv, **kw):
        assert argv[:3] == ["recall","--memory","local"]
        assert argv[-2] == "--"
        return safe_id("ours") + " Use a stop token."
    reader = MemoryReader(data, run=recall)
    case = RecallCase(id="a", query="--not-a-flag", expected_session=safe_id("ours"), expected_text="stop token")
    assert evaluate(reader, [case])["hits"] == 1
    with pytest.raises(ValueError):
        reader.get("../other", 0, 1)
    assert {t.name for t in asyncio.run(build_mcp(reader).list_tools())} == {"recall","get","status"}


def test_index_watcher_filters_scope(tmp_path):
    assert relevant(tmp_path, str(tmp_path / "src/a.cpp"))
    assert relevant(tmp_path, str(tmp_path / ".git/index"))
    assert relevant(tmp_path, str(tmp_path / "src"))
    for name in ("build/a.cpp", ".secret/a.cpp", "opencode.jsonc", "credentials/key.txt", "a.png"):
        assert not relevant(tmp_path, str(tmp_path / name))
    assert not relevant(tmp_path, str(tmp_path.parent / "other.cpp"))


def test_memory_maintenance_nono_grants_are_minimal(tmp_path, monkeypatch):
    from modern_harness.worker_config import WorkerConfig
    from modern_harness.worker_agent import sandbox_command, merged_config
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr("modern_harness.worker_agent.managed_cache", lambda: tmp_path/"cache")
    monkeypatch.setattr("modern_harness.worker_agent.executable", lambda _: "/usr/bin/nono")
    workspace = tmp_path / "repo"
    workspace.mkdir()
    selection = Selection("repo", (Checkout("repo",workspace,"write"),))
    tool = tmp_path / "funes"
    tool.write_text("test artifact")
    tool.chmod(0o700)
    models = tmp_path / "models"
    models.mkdir()
    config_dir = tmp_path/"config"
    config_dir.mkdir()
    cfg = WorkerConfig.model_validate({
        "agent":{}, "server":{"gateway":"http://gateway.example.test:4000/v1","knowledge":"http://knowledge.example.test:8001"},
        "intelligence":{"session_memory":{"allow_local_transcripts":True,"executable":str(tool),
            "executable_sha256":digest(tool),"version":"1.14.0","model_cache":str(models)}}})
    args = sandbox_command(cfg, selection, config_dir, canary_path=tmp_path/"socket", memory_index=True)
    assert "--block-net" in args and "--allow-domain" not in args
    grants = {args[i+1] for i,a in enumerate(args) if a == "--allow"}
    assert grants == {str(scope_root(selection))}
    assert str(workspace) in {args[i+1] for i,a in enumerate(args) if a == "--read"}
    assert str(tool) in {args[i+1] for i,a in enumerate(args) if a == "--read-file"}
    assert str(tmp_path) not in args
    config = merged_config({}, cfg, config_dir)
    assert "session_memory" in config["mcp"]["servers"]
    assert config["mcp"]["servers"]["session_memory"]["type"] == "local"
    tool.write_text("tampered")
    with pytest.raises(ValueError, match="digest mismatch"):
        sandbox_command(cfg, selection, config_dir, canary_path=tmp_path/"socket", memory_index=True)
