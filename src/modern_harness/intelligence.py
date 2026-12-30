"""Opt-in code intelligence configuration and constrained stdio tool gateway."""
import asyncio
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import yaml

from pydantic import Field

from .worker_config import Intelligence, SemanticNavigation
from .workspaces import Selection

MCP_NAME = "code_semantic_navigation"
NAVIGATION_TOOLS = frozenset({"get_symbols_overview", "find_symbol", "find_referencing_symbols"})


def sha256(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def validate_navigation(spec: SemanticNavigation, selection: Selection, cache: Path):
    root = Path(spec.installation).expanduser().resolve(strict=True)
    if not root.is_dir() or not (root / "pyvenv.cfg").is_file():
        raise ValueError("Serena installation must be a dedicated tool environment")
    for checkout in selection.checkouts:
        if root.is_relative_to(checkout.root) or checkout.root.is_relative_to(root):
            raise ValueError("Serena installation overlaps an approved checkout")
    if root.is_relative_to(cache) or cache.is_relative_to(root):
        raise ValueError("Serena installation overlaps writable managed cache")
    exe = Path(spec.executable).expanduser()
    if not exe.is_absolute() or exe.parent != root / "bin" or not exe.resolve(strict=True).is_relative_to(root):
        raise ValueError("Serena executable must be inside the dedicated installation")
    clangd = Path(spec.clangd).expanduser().resolve(strict=True)
    for path in (exe, clangd):
        if not path.is_file() or not os.access(path, os.X_OK):
            raise ValueError(f"Not an executable tool: {path}")
        for checkout in selection.checkouts:
            if path.resolve().is_relative_to(checkout.root):
                raise ValueError("Tool executable is inside a checkout")
        if path.resolve().is_relative_to(cache):
            raise ValueError("Tool executable is inside writable managed cache")
    if sha256(exe) != spec.executable_sha256 or sha256(clangd) != spec.clangd_sha256:
        raise ValueError("Code intelligence executable digest mismatch; requalify the pinned installation")
    if spec.clangd_root:
        from .clangd_install import tree_digest
        bundle = Path(spec.clangd_root).resolve(strict=True)
        if str(bundle) != spec.clangd_root or not clangd.is_relative_to(bundle):
            raise ValueError("Invalid clangd bundle root")
        if any(bundle.is_relative_to(other) or other.is_relative_to(bundle)
               for other in (cache, *(c.root for c in selection.checkouts))):
            raise ValueError("Clangd installation overlaps writable state")
        if tree_digest(bundle) != spec.clangd_tree_sha256:
            raise ValueError("Managed clangd resource tree digest mismatch")
    if spec.dependency_sha256 is not None:
        from .intelligence_setup import dependency_digest
        if dependency_digest(root) != spec.dependency_sha256:
            raise ValueError("Serena installed dependency digest mismatch; requalify the installation")
    # Configuration is operator-owned and copied into the private session directory.
    config = Path(spec.config).expanduser().resolve(strict=True)
    for other in (cache, *(c.root for c in selection.checkouts)):
        if config.is_relative_to(other):
            raise ValueError("Serena configuration must be outside writable checkout/cache")
    if not config.is_file() or config.stat().st_size > 128_000:
        raise ValueError("Expected bounded Serena configuration file")
    check_serena_config(spec, config, selection.cwd)
    if spec.require_compilation_database:
        validate_compilation_database(selection)
    return root, clangd, config


def validate_compilation_database(selection):
    db = selection.cwd / "compile_commands.json"
    if not db.is_file() or not any(db.resolve().is_relative_to(c.root) for c in selection.checkouts):
        raise ValueError("Configure real compile_commands.json in the approved checkout root before enabling Serena")
    if db.stat().st_size > 64 * 1024 * 1024:
        raise ValueError("Compilation database exceeds 64 MiB pilot limit")
    entries = json.loads(db.read_text())
    if not isinstance(entries, list) or not entries or any(
        not isinstance(e, dict) or not {"directory", "file"} <= e.keys()
        or not ("arguments" in e or "command" in e) for e in entries
    ):
        raise ValueError("Invalid or empty compilation database")


def check_serena_config(spec, config, project):
    data = yaml.safe_load(config.read_text())
    if not isinstance(data, dict) or data.get("web_dashboard") is not False:
        raise ValueError("Set web_dashboard: false in dedicated Serena configuration")
    if data.get("web_dashboard_open_on_launch") is not False:
        raise ValueError("Set web_dashboard_open_on_launch: false in dedicated Serena configuration")
    settings = data.get("ls_specific_settings", {}).get("cpp", {})
    if settings.get("ls_path") != spec.clangd or any(
        name in settings for name in ("ls_args", "ls_base_cmd")
    ):
        raise ValueError("Set cpp.ls_path to the pinned clangd path; no custom launcher arguments")
    project_config = project / ".serena/project.yml"
    if not project_config.is_file() or not project_config.resolve().is_relative_to(project):
        raise ValueError("Prepare .serena/project.yml explicitly for the C++ navigation pilot")
    if project_config.stat().st_size > 128_000:
        raise ValueError("Serena project configuration too large")
    project_data = yaml.safe_load(project_config.read_text())
    if not isinstance(project_data, dict) or project_data.get("language_servers") != ["cpp"]:
        raise ValueError("Configure only language_servers: [cpp] for this pilot")
    local = project / ".serena/project.local.yml"
    if local.exists():
        raise ValueError("Remove or explicitly merge Serena project.local.yml before using managed navigation")
    if project_data.get("activation_command") or project_data.get("ls_additional_workspace_folders") or project_data.get("additional_workspace_folders"):
        raise ValueError("Managed Serena does not allow activation commands or additional workspaces")
    if project_data.get("language_backend") not in (None, "LSP") or project_data.get("agent_interface") not in (None, "tools"):
        raise ValueError("Managed Serena requires LSP and individual tools")
    if project_data.get("ls_specific_settings"):
        raise ValueError("Project cannot override the pinned language server configuration")


def navigation_config(spec: SemanticNavigation, session: Path):
    return {"type": "local",
            "command": [sys.executable, "-I", "-m", "modern_harness.cli", "_semantic_navigation",
                        str(session / "intelligence.json")],
            "cwd": ".", "protocol": "legacy", "codemode": False, "pool": False}


def prepare_session(intelligence: Intelligence, selection: Selection, session: Path, cache: Path):
    config = {"auto_index": intelligence.auto_index, "watch_files": intelligence.watch_files, "task_context": intelligence.task_context, "code_graph": intelligence.code_graph, "learning": intelligence.learning}
    if intelligence.semantic_navigation is not None:
        spec = intelligence.semantic_navigation
        _, _, source = validate_navigation(spec, selection, cache)
        config["semantic_navigation"] = spec.model_dump(mode="json")
        # No host config writes by the MCP. A fresh copy will be used in a private cache directory.
        (session / "serena_config.yml").write_bytes(source.read_bytes())
        config["workspace"] = selection.encode()
    path = session / "intelligence.json"
    path.write_text(json.dumps(config))
    path.chmod(0o600)
    return path


def allowed_tools(tools):
    """Allow only the exact, read-oriented tool names, no shell/edit/memory proxy."""
    return [t for t in tools if t.name in NAVIGATION_TOOLS]


async def serve_navigation(path):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    from mcp.server import Server
    from mcp.server.stdio import stdio_server
    from mcp.types import CallToolResult
    from .workspaces import decode
    from .repository import cache_dir

    path = Path(path).resolve()
    data = json.loads(path.read_text())
    spec = SemanticNavigation.model_validate(data["semantic_navigation"])
    selection = decode(data["workspace"], Path.cwd())
    cache = cache_dir().resolve()
    check_serena_config(spec, path.parent / "serena_config.yml", selection.cwd)
    # Host already validated the pins before creating this read-only session.
    # Check executable hashes again without reading the original host config.
    if sha256(spec.executable) != spec.executable_sha256 or sha256(spec.clangd) != spec.clangd_sha256:
        raise ValueError("Code intelligence executable digest changed")
    # An isolated cache rather than the user's existing Serena installation.
    cache.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="serena-", dir=cache) as home:
        (Path(home) / "serena_config.yml").write_bytes((path.parent / "serena_config.yml").read_bytes())
        env = {k: os.environ[k] for k in ("PATH", "HOME", "LANG", "LC_ALL", "LC_CTYPE",
                                          "SSL_CERT_FILE", "SSL_CERT_DIR") if k in os.environ}
        env.update(SERENA_HOME=home, UV_OFFLINE="1", PIP_NO_INDEX="1", PYTHONDONTWRITEBYTECODE="1",
                   PATH=str(Path(spec.installation) / "bin") + ":/usr/bin:/bin")
        params = StdioServerParameters(command=spec.executable,
                                       args=["start-mcp-server", "--project", str(selection.cwd),
                                             "--context", "ide", "--mode", "planning", "--mode", "no-memories",
                                             "--mode", "no-onboarding", "--language-backend", "LSP",
                                             "--agent-interface", "tools", "--transport", "stdio",
                                             "--enable-web-dashboard", "false", "--enable-gui-log-window", "false",
                                             "--open-web-dashboard", "false"],
                                       cwd=str(selection.cwd), env=env)
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as upstream:
                await asyncio.wait_for(upstream.initialize(), timeout=spec.timeout)
                async def catalogue():
                    result = await asyncio.wait_for(upstream.list_tools(), timeout=spec.timeout)
                    tools = allowed_tools(result.tools)
                    if {t.name for t in tools} != NAVIGATION_TOOLS:
                        raise RuntimeError("Pinned Serena lacks required navigation tools")
                    return tools
                await catalogue()
                server = Server(MCP_NAME, instructions="Symbol navigation in the primary approved checkout. Verify references against live source; no edits or memory.")
                @server.list_tools()
                async def list_tools():
                    return await catalogue()

                @server.call_tool()
                async def call_tool(name, arguments):
                    from .tool_telemetry import observe,record_protocol_result
                    with observe("mcp_serena",name,producer="sandbox_mcp") as span:
                        if name not in NAVIGATION_TOOLS:
                            raise ValueError("Tool is not approved")
                        # All file arguments in the qualified API are relative to the primary checkout.
                        for k in ("relative_path",):
                            value = arguments.get(k)
                            if value is not None:
                                p = Path(value)
                                if p.is_absolute() or not (selection.cwd / p).resolve().is_relative_to(selection.cwd):
                                    raise ValueError("Path outside approved primary checkout")
                        result = await asyncio.wait_for(upstream.call_tool(name, arguments), timeout=spec.timeout)
                        if len(result.model_dump_json()) > 120_000:
                            raise ValueError("Navigation output too large; narrow the query")
                        validated=CallToolResult.model_validate(result.model_dump())
                        record_protocol_result(validated,span)
                        return validated

                async with stdio_server() as (client_read, client_write):
                    await server.run(client_read, client_write, server.create_initialization_options())


def run_navigation(path):
    asyncio.run(serve_navigation(path))

def session_settings():
    value = os.getenv("HARNESS_INTELLIGENCE_CONFIG")
    return json.loads(Path(value).read_text()) if value else {}


def refresh_inside():
    """Only during a fresh authorized agent launch, never on attachment or doctor."""
    if not session_settings().get("auto_index"):
        return
    from .worker_mcp import WorkerKnowledge
    from .workspaces import decode
    worker = WorkerKnowledge(Path.cwd(), os.environ["HARNESS_URL"], os.environ["HARNESS_API_KEY"],
                             selection=decode(os.getenv("HARNESS_WORKSPACE"), Path.cwd()))
    result = worker.index_all()
    # Report status without source text, credentials, or paths in the TUI.
    print("Harness startup index: " + json.dumps([
        {k: item[k] for k in ("repository_id", "changed", "removed", "unchanged", "total")}
        for item in result]), file=sys.stderr)


def status(cfg, selection, cache):
    spec = cfg.intelligence.semantic_navigation
    from .lifecycle_config import selected_live_policy
    result = {"startup_index": cfg.intelligence.auto_index, "watch_files": cfg.intelligence.auto_index and cfg.intelligence.watch_files, "task_context": cfg.intelligence.task_context, "learning": cfg.intelligence.learning,
              "refresh_interval_seconds": cfg.intelligence.refresh_interval_seconds,
              "public_research": cfg.intelligence.public_research,
              "session_memory": {"enabled": cfg.intelligence.session_memory is not None, "local_only": True},
              "live_research": selected_live_policy(cfg.intelligence.lifecycle, selection) is not None,
              "lifecycle": {"enabled": cfg.intelligence.lifecycle.enabled, "learn_on_exit": cfg.intelligence.lifecycle.learn_on_exit,
                            "project_profile": cfg.intelligence.lifecycle.for_root(selection.cwd) is not None,
                            "publish_outcomes": cfg.intelligence.lifecycle.publish_outcomes},
              "semantic_navigation": {"enabled": spec is not None},
              "release_gate": "actual worker nono/OpenCode acceptance required"}
    if spec is not None:
        validate_navigation(spec, selection, cache)
        result["semantic_navigation"].update(version=spec.version, pins="verified",
                                            tools=sorted(NAVIGATION_TOOLS), dependency_pin=bool(spec.dependency_sha256),
                                            repository=selection.primary,
                                            runtime="not checked; run harness agent --check")
    if cfg.intelligence.code_graph:
        from .code_graph import Graph
        result["code_graph"] = Graph(selection, cache).status()
    return result
