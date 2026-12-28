import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from modern_harness.intelligence import (NAVIGATION_TOOLS, MCP_NAME, allowed_tools, sha256,
    prepare_session, validate_navigation, refresh_inside, status)
from modern_harness.worker_agent import merged_config, sandbox_command
from modern_harness.worker_config import WorkerConfig
from modern_harness.workspaces import single


def fixture(tmp_path):
    checkout = tmp_path / "checkout"
    subprocess.run(["git", "init", "-q", str(checkout)], check=True)
    (checkout / ".serena").mkdir()
    (checkout / ".serena/project.yml").write_text("language_servers: [cpp]\n")
    (checkout / "compile_commands.json").write_text(json.dumps([
        {"directory": str(checkout), "file": "test.cpp", "arguments": ["clang++", "test.cpp"]}]))
    installation = tmp_path / "tool"
    (installation / "bin").mkdir(parents=True)
    (installation / "pyvenv.cfg").touch()
    exe = installation / "bin/serena"
    exe.write_text(f"#!{sys.executable}\n" + '''
import os
from mcp.server.fastmcp import FastMCP
assert not os.getenv("HARNESS_API_KEY")
assert os.getenv("UV_OFFLINE") == "1"
mcp = FastMCP("synthetic-serena")
@mcp.tool()
def find_symbol(name_path_pattern: str, relative_path: str = ".") -> str:
    return name_path_pattern
@mcp.tool()
def find_referencing_symbols(name_path: str, relative_path: str) -> str:
    return relative_path
@mcp.tool()
def get_symbols_overview(relative_path: str) -> str:
    return relative_path
@mcp.tool()
def execute_shell_command(command: str) -> str:
    raise AssertionError("must never execute")
mcp.run()
''')
    exe.chmod(0o700)
    clangd = installation / "bin/clangd"
    clangd.write_text("#!/bin/sh\nexit 0\n")
    clangd.chmod(0o700)
    conf = tmp_path / "serena.yml"
    conf.write_text("web_dashboard: false\nweb_dashboard_open_on_launch: false\nls_specific_settings:\n  cpp:\n    ls_path: " + str(clangd) + "\n")
    config = WorkerConfig.model_validate({
        "server": {"host": "nas.example.internal"}, "agent": {},
        "intelligence": {"auto_index": True, "semantic_navigation": {
            "installation": str(installation), "executable": str(exe), "executable_sha256": sha256(exe),
            "clangd": str(clangd), "clangd_sha256": sha256(clangd), "config": str(conf), "version": "fixture",
        }}
    })
    return config, single(checkout)


def test_pilot_pins_and_managed_catalogue(tmp_path, monkeypatch):
    cfg, selection = fixture(tmp_path)
    cache = tmp_path / "cache"
    session = tmp_path / "session"
    session.mkdir()
    spec = cfg.intelligence.semantic_navigation
    assert status(cfg, selection, cache)["semantic_navigation"]["pins"] == "verified"
    path = prepare_session(cfg.intelligence, selection, session, cache)
    assert path.stat().st_mode & 0o777 == 0o600
    servers = merged_config({}, cfg, session)["mcp"]["servers"]
    assert MCP_NAME in servers
    assert "_semantic_navigation" in servers[MCP_NAME]["command"]
    monkeypatch.setattr("modern_harness.worker_agent.executable", lambda n: "/usr/bin/" + n)
    monkeypatch.setattr("modern_harness.worker_agent.managed_cache", lambda: cache)
    args = sandbox_command(cfg, selection, session, canary_path=tmp_path / "host.sock")
    reads = [args[i+1] for i, a in enumerate(args) if a in ("--read", "--read-file")]
    writes = [args[i+1] for i, a in enumerate(args) if a == "--allow"]
    assert spec.installation in reads and spec.clangd in reads
    assert spec.installation not in writes
    preflight = sandbox_command(cfg, selection, session, canary_path=tmp_path / "host.sock", refresh=True)
    assert preflight[-1] == "_agent_refresh"
    assert "--allow-unix-socket" not in preflight
    assert [args[i+1] for i, a in enumerate(args) if a == "--allow-domain"] == ["nas.example.internal"]
    assert [t.name for t in allowed_tools([SimpleNamespace(name="find_symbol"), SimpleNamespace(name="execute_shell_command")])] == ["find_symbol"]
    Path(spec.clangd).write_text("changed")
    with pytest.raises(ValueError, match="digest mismatch"):
        validate_navigation(spec, selection, cache)
    cfg.intelligence.semantic_navigation = None
    assert MCP_NAME not in merged_config({"mcp": {"servers": {MCP_NAME: {}}}}, cfg)["mcp"]["servers"]


def test_pilot_refuses_unprepared_or_overridden_project(tmp_path):
    cfg, selection = fixture(tmp_path)
    spec = cfg.intelligence.semantic_navigation
    db = selection.cwd / "compile_commands.json"
    db.write_text("[]")
    with pytest.raises(ValueError, match="Invalid or empty"):
        validate_navigation(spec, selection, tmp_path / "cache")
    db.unlink()
    with pytest.raises(ValueError, match="compile_commands"):
        validate_navigation(spec, selection, tmp_path / "cache")
    spec.require_compilation_database = False
    (selection.cwd / ".serena/project.yml").write_text("language_servers: [cpp]\nls_specific_settings: {cpp: {ls_path: /tmp/other}}\n")
    with pytest.raises(ValueError, match="override"):
        validate_navigation(spec, selection, tmp_path / "cache")


def test_navigation_real_stdio_filter(tmp_path):
    cfg, selection = fixture(tmp_path)
    session = tmp_path / "session"
    session.mkdir()
    cache = tmp_path / "cache"
    path = prepare_session(cfg.intelligence, selection, session, cache)
    params = StdioServerParameters(command=sys.executable,
        args=["-I", "-m", "modern_harness.cli", "_semantic_navigation", str(path)],
        cwd=str(selection.cwd), env={"HARNESS_API_KEY": "synthetic-secret", "HARNESS_CACHE_DIR": str(cache)})

    async def verify():
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as mcp:
                await mcp.initialize()
                assert {t.name for t in (await mcp.list_tools()).tools} == NAVIGATION_TOOLS
                result = await mcp.call_tool("find_symbol", {"name_path_pattern": "example"})
                assert not result.isError and result.content[0].text == "example"
                result = await mcp.call_tool("execute_shell_command", {"command": "false"})
                assert result.isError
                result = await mcp.call_tool("find_symbol", {"name_path_pattern": "example", "relative_path": "../unapproved"})
                assert result.isError
    asyncio.run(asyncio.wait_for(verify(), timeout=30))


def test_refresh_is_opt_in(monkeypatch, tmp_path):
    cfg, selection = fixture(tmp_path)
    monkeypatch.chdir(selection.cwd)
    monkeypatch.setenv("HARNESS_WORKSPACE", selection.encode())
    monkeypatch.setenv("HARNESS_URL", "http://nas.example.internal:8001")
    monkeypatch.setenv("HARNESS_API_KEY", "synthetic")
    calls = []
    def index(self):
        calls.append(self.selected())
        return [{"repository_id": "id", "changed": 0, "removed": 0, "unchanged": 1, "total": 1}]
    monkeypatch.setattr("modern_harness.worker_mcp.WorkerKnowledge.index_all", index)
    monkeypatch.delenv("HARNESS_INTELLIGENCE_CONFIG", raising=False)
    refresh_inside()
    assert calls == []
    path = tmp_path / "intelligence.json"
    path.write_text('{"auto_index":true}')
    monkeypatch.setenv("HARNESS_INTELLIGENCE_CONFIG", str(path))
    refresh_inside()
    assert calls == [selection]
