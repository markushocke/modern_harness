"""Generate ephemeral configuration and launch the agent only inside nono."""
import asyncio
import errno
import json
import os
from pathlib import Path
import subprocess
import socket
import sys
import tempfile
from urllib.parse import urlsplit
import httpx
import json5
from .knowledge_client import client, request
from .worker_mcp import TOOLS
from .workspaces import Selection, single, decode
from .worker_config import default_config
from .worker_services import executable, state_dir as deployment_state
from .project_runtime import state_dir, root as project_root, child_paths
from .gateway_timeouts import live_response_timeout_seconds, research_tool_timeout_seconds
from .context_limits import LEGACY_CONTEXT_LIMIT, DEFAULT_INFERENCE_TIMEOUT


def local_mcp(server_url, task_context=False, learning=False, refresh_interval=0, public_research=False, checkpoint=False, learn_checkpoint=False, topic_ids=(), graph_enabled=False, navigation_enabled=False, live_gateway=None, live_timeout=100):
    result = {"type": "local", "command": [sys.executable, "-I", "-m", "modern_harness.cli", "mcp"],
            "cwd": ".", "protocol": "legacy", "codemode": False, "pool": False,
            "environment": {"HARNESS_URL": server_url, "HARNESS_API_KEY": "{env:HARNESS_API_KEY}",
                            "HARNESS_WORKSPACE": "{env:HARNESS_WORKSPACE}",
                            "HARNESS_TASK_CONTEXT": "1" if task_context else "0",
                            "HARNESS_LEARNING": "1" if learning else "0",
                            "HARNESS_REFRESH_INTERVAL": str(refresh_interval),
                            "HARNESS_PUBLIC_RESEARCH": "1" if public_research else "0",
                            "HARNESS_CODE_GRAPH": "1" if graph_enabled else "0",
                            "HARNESS_NAVIGATION": "1" if navigation_enabled else "0"}}
    if live_gateway:
        result["environment"].update(HARNESS_LIVE_RESEARCH_ENABLED="1",
                                     HARNESS_GATEWAY_URL=live_gateway,
                                     HARNESS_LIVE_RESEARCH_TIMEOUT=str(live_timeout),
                                     HARNESS_MODEL_KEY="{env:HARNESS_MODEL_KEY}")
    if os.getenv("HARNESS_PROJECT_GOAL_WORKFLOW") == "1":
        result["environment"]["HARNESS_PROJECT_GOAL_WORKFLOW"] = "1"
    if os.getenv("HARNESS_PROJECT_NOTES") == "0":
        result["environment"]["HARNESS_PROJECT_NOTES"] = "0"
    if checkpoint:
        result["environment"]["HARNESS_CHECKPOINT_ID"] = "{env:HARNESS_CHECKPOINT_ID}"
        result["environment"]["HARNESS_LEARN_CHECKPOINT"] = "1" if learn_checkpoint else "0"
        result["environment"]["HARNESS_RESEARCH_TOPIC_IDS"] = json.dumps(list(topic_ids))
    return result


def merged_config(base, cfg, session=None, *, checkpoint=False, live_policy=None):
    if not isinstance(base, dict):
        raise ValueError("OpenCode configuration must be an object")
    # OpenCode V2 provider is generated from the same gateway contract as doctor.
    config = json.loads(json.dumps(base))
    if "provider" in config:
        raise ValueError("OpenCode V1 provider schema; use an optional V2 base configuration")
    providers = config.setdefault("providers", {})
    if not isinstance(providers, dict):
        raise ValueError("Expected OpenCode V2 providers object")
    model_key = "HARNESS_MODEL_KEY" if cfg.server.intelligence else "HARNESS_API_KEY"
    providers["harness"] = {
        "name": "Modern Harness", "package": "@opencode/ai/providers/openai-compatible",
        "env": [model_key],
        "settings": {"baseURL": cfg.server.gateway, "apiKey": "{env:" + model_key + "}"},
        "models": {cfg.server.model: {"name": "Harness / Strata",
                   "capabilities": {"tools": True, "input": ["text"], "output": ["text"]},
                   "limit": {"context": cfg.agent.context, "output": cfg.agent.output}}},
    }
    if live_policy is not None:
        if not cfg.server.intelligence:
            raise ValueError("Live research requires the scoped Intelligence Gateway")
        # OpenCode V2 waits for response headers before the stream starts.
        # Only the actually authorized session receives the longer limit.
        providers["harness"]["settings"]["headerTimeout"] = (
            live_response_timeout_seconds(live_policy.timeout_seconds, cfg.inference.request_timeout_seconds) * 1000)
    elif cfg.agent.context > LEGACY_CONTEXT_LIMIT or cfg.inference.request_timeout_seconds != DEFAULT_INFERENCE_TIMEOUT:
        providers["harness"]["settings"]["headerTimeout"] = (
            live_response_timeout_seconds(0, cfg.inference.request_timeout_seconds) * 1000)
    if os.getenv("HARNESS_PROJECT_GOAL_WORKFLOW") == "1":
        from .goal_gateway import QUALIFICATION_SECONDS
        # Qualification uses at most two bounded local calls before ordinary
        # inference. Preserve the existing live research and inference budgets.
        settings=providers["harness"]["settings"]
        settings["headerTimeout"] = settings.get("headerTimeout", live_response_timeout_seconds(
            0,cfg.inference.request_timeout_seconds)*1000) + QUALIFICATION_SECONDS*1000
    config["model"] = "harness/" + cfg.server.model
    mcp = config.setdefault("mcp", {})
    if not isinstance(mcp, dict):
        raise ValueError("Expected OpenCode V2 mcp object")
    servers = mcp.setdefault("servers", {})
    if not isinstance(servers, dict):
        raise ValueError("Expected OpenCode V2 mcp.servers object")
    if any(k in mcp for k in ("harness", "harness_worker")):
        raise ValueError("Legacy OpenCode V1 MCP config; use V2 mcp.servers")
    for old in ("harness", "harness_worker"):
        servers.pop(old, None)
    life = cfg.intelligence.lifecycle
    topic_ids = [t.id for t in life.research.topics] if life.research else []
    servers["harness_knowledge"] = local_mcp(cfg.server.knowledge, cfg.intelligence.task_context,
                                           cfg.intelligence.learning, 0 if cfg.intelligence.auto_index else cfg.intelligence.refresh_interval_seconds,
                                           cfg.intelligence.public_research, checkpoint, life.learn_on_exit, topic_ids,
                                           graph_enabled=cfg.intelligence.code_graph,
                                           navigation_enabled=cfg.intelligence.semantic_navigation is not None,
                                           live_gateway=cfg.server.gateway if live_policy is not None else None,
                                           live_timeout=research_tool_timeout_seconds(live_policy.timeout_seconds) if live_policy is not None else 100)
    from .intelligence import MCP_NAME, navigation_config
    servers.pop(MCP_NAME, None)
    if cfg.intelligence.semantic_navigation is not None:
        if session is None:
            raise ValueError("Semantic navigation requires a managed session")
        servers[MCP_NAME] = navigation_config(cfg.intelligence.semantic_navigation, session)
    from .code_graph import NAME as GRAPH_NAME
    servers.pop(GRAPH_NAME, None)
    if cfg.intelligence.code_graph:
        servers[GRAPH_NAME] = {"type": "local", "command": [sys.executable, "-I", "-m", "modern_harness.cli", "_code_graph"],
                               "cwd": ".", "protocol": "legacy", "codemode": False, "pool": False,
                               "environment": {"HARNESS_WORKSPACE": "{env:HARNESS_WORKSPACE}"}}
    from .session_memory import NAME as MEMORY_NAME
    servers.pop(MEMORY_NAME, None)
    if cfg.intelligence.session_memory is not None:
        if session is None:
            raise ValueError("Session memory requires the managed session")
        servers[MEMORY_NAME] = {"type": "local", "command": [sys.executable, "-I", "-m",
            "modern_harness.cli", "_session_memory_mcp", str(session / "session-memory.json")],
            "cwd": ".", "protocol": "legacy", "codemode": False, "pool": False}
        servers["harness_knowledge"]["environment"]["HARNESS_FUNES_CONFIG"] = str(session / "session-memory.json")
    return config


def _outside_workspace(path, root, label):
    path = Path(path).expanduser().resolve()
    if path == root or path.is_relative_to(root):
        raise ValueError(f"{label} is inside an approved checkout or managed cache; install/copy it outside: {path}")
    return path


def global_config(cfg):
    if cfg.agent.config:
        return Path(cfg.agent.config).expanduser().resolve()
    candidates = [p for p in (default_config().parent / "opencode.json",
                              default_config().parent / "opencode.jsonc") if p.exists()]
    if len(candidates) > 1:
        raise ValueError("Both global opencode.json and opencode.jsonc exist; select agent.config explicitly")
    return candidates[0].resolve() if candidates else None


def managed_cache():
    from .project_runtime import cache_dir
    return cache_dir()


def privileged_ipc_paths():
    """The exact host sockets probed by the agent's fail-closed IPC check."""
    runtime = Path(os.getenv("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}"))
    paths = [runtime / "bus", runtime / "systemd/private", Path("/var/run/docker.sock"),
             runtime / "docker.sock", runtime / "podman/podman.sock", Path("/run/dbus/system_bus_socket")]
    if project_root() is not None:
        for host in {Path(f"/run/user/{os.getuid()}"), Path(os.getenv("HARNESS_HOST_RUNTIME", str(runtime)))}:
            for name in ("bus", "systemd/private", "docker.sock", "podman/podman.sock"):
                path = host / name
                if path not in paths:
                    paths.append(path)
    return tuple(paths)



def sandbox_command(cfg, selection, config_dir, *, canary_path, check=False, refresh=False, lan_socket=None, attach_socket=None, verification=False, graph_build=False, graph_tools=(), memory_index=False, memory_probe=None, browser_capture=None, package_socket=None, qualification=False):
    # All arguments are argv elements, no shell interpolation and no fallback without nono.
    agent = cfg.agent
    domains = sorted({urlsplit(u).hostname for u in (cfg.server.gateway, cfg.server.knowledge)})
    if sum(bool(x) for x in (check, refresh, lan_socket, attach_socket, verification, graph_build, memory_index, browser_capture)) > 1:
        raise ValueError("Choose exactly one agent execution mode")
    if graph_tools and not graph_build:
        raise ValueError("Graph tool grants are restricted to offline graph generation")
    if qualification and (not check or project_root() is None):
        raise ValueError("Qualification requires an actual project check")
    interactive = qualification or not (check or refresh or attach_socket or verification or graph_build or memory_index or browser_capture)
    if package_socket is not None and (not interactive or project_root() is None or not cfg.agent.package_sources):
        raise ValueError("Package IPC is restricted to approved project agent sessions")
    tool_path = None
    tool_files = ()
    if interactive and project_root() is not None and agent.tools:
        from .project_tools import tool_shims
        tool_path, tool_files = tool_shims(config_dir, agent.tools)
    cache = managed_cache()
    profile = agent.profile
    prefix = []
    # Resolve once on the trusted owner before HOME is relocated. The upstream
    # nono OpenCode profile grants paths relative to its scoped HOME, which
    # cannot authorize a host-installed OpenCode executable outside that HOME.
    # Only the modes that actually spawn OpenCode receive this capability.
    opencode = None
    if qualification or not (check or refresh or verification or graph_build or memory_index or browser_capture):
        opencode = executable(agent.executable)
        if project_root() is not None:
            opencode = str(Path(opencode).resolve())
    if project_root() is not None:
        # Resolve the validated host-owned definition before relocating HOME.
        # Built-in OpenCode profile paths must resolve within the project too;
        # isolation canaries reject a runtime that still grants legacy state.
        profile = str((Path(os.getenv("XDG_CONFIG_HOME", str(Path.home() / ".config"))) /
                       "nono/profiles/harness-opencode.json").resolve(strict=True))
        prefix = ["env", *[f"{k}={v}" for k, v in child_paths().items() if k != "HARNESS_PROJECT_RUNTIME"]]
    command = [*prefix, executable(agent.nono), "run", "-vv", "--profile", profile,
               "--isolate", "net,loopback", "--read", str(config_dir)]
    if project_root() is not None:
        from .project_runtime import writable_agent_paths, tool_journal_path
        # The agent root contains native nono's protected state. Use application
        # leaves plus the exact current-session journal, not recursive parents.
        for path in writable_agent_paths():
            command.extend(["--allow", str(path)])
        journal = tool_journal_path()
        if journal is not None:
            command.extend(["--allow-file", str(journal)])
        if opencode is not None:
            command.extend(["--read-file", opencode])
        for path in tool_files:
            command.extend(["--read-file", str(path)])
    if selection.cwd in selection.writable and not memory_index and not browser_capture:
        command.append("--allow-cwd")
    if attach_socket is None and not (verification or graph_build or memory_index or browser_capture):
        cache.mkdir(mode=0o700, parents=True, exist_ok=True)
        command.extend(["--allow", str(cache)])
    else:
        # Attached terminals and offline verification need no gateway routes.
        command.append("--block-net")
    for root in selection.writable:
        command.extend(["--read" if memory_index or browser_capture else "--allow", str(root)])
    for root in selection.readonly:
        command.extend(["--read", str(root)])
    for p in (Path(sys.prefix), Path(__file__).parent, *map(Path, agent.read)):
        path = p.expanduser().resolve()
        command.extend(["--read-file" if path.is_file() else "--read", str(path)])
    if attach_socket is None and not (verification or graph_build or memory_index or browser_capture):
        spec = cfg.intelligence.semantic_navigation
        if spec is not None:
            from .intelligence import validate_navigation
            installation, clangd, _ = validate_navigation(spec, selection, cache)
            command.extend(["--read", str(installation), "--read-file", str(clangd)])
            if spec.clangd_root:
                command.extend(["--read", spec.clangd_root])
        for host in domains:
            command.extend(["--allow-domain", host])
    if cfg.intelligence.session_memory is not None and attach_socket is None and not (verification or graph_build or refresh):
        from .session_memory import validate
        exe, models, memory_root = validate(cfg.intelligence.session_memory, selection, cache)
        command.extend(["--read-file", str(exe), "--read", str(models), "--allow", str(memory_root)])
    if browser_capture:
        browser, output = browser_capture
        command.extend(["--read-file", str(browser), "--allow", str(output)])
    if graph_build:
        for path in graph_tools:
            command.extend(["--read-file", str(path)])
    # These probes are intentionally denied. Suppress only their save-profile
    # suggestions, not the diagnostics or enforcement. The canary is unique to
    # this invocation, so never persist it (or grant a broader parent path).
    for path in (Path(canary_path), *privileged_ipc_paths()):
        command.extend(["--suppress-save-prompt", str(path)])
    if memory_probe:
        command.extend(["--suppress-save-prompt", memory_probe])
    if cfg.deployment_host:
        from .credentials import FILES, key_path
        for name in FILES:
            if name != "HARNESS_API_KEY" or project_root() is not None:
                command.extend(["--suppress-save-prompt", str(key_path(name))])
        if cfg.privileged_socket:
            command.extend(["--suppress-save-prompt", cfg.privileged_socket])
    if cfg.server.intelligence and not (verification or graph_build or refresh or attach_socket or memory_index):
        from .credentials import key_path
        command.extend(["--suppress-save-prompt", str(key_path("HARNESS_GATEWAY_ADMIN_KEY"))])
    sock = lan_socket or attach_socket
    if sock is not None:
        # Exact CONNECT-only frontend capability. Network namespace stays enabled.
        command.extend(["--allow-unix-socket", str(sock)])
    if package_socket is not None:
        # A distinct purpose-built download-only protocol, never a daemon/host shell.
        command.extend(["--allow-unix-socket", str(package_socket)])
    command.extend(["--", "env", "NO_PROXY=localhost,127.0.0.1,::1", "no_proxy=localhost,127.0.0.1,::1"])
    tail = (["_project_capture", str(Path(config_dir) / "browser.json")] if browser_capture else
            ["_session_memory_index", str(Path(config_dir) / "session-memory.json")] if memory_index else
            ["_verify", str(Path(config_dir) / "verification.json")] if verification else
            ["_graph_build", str(Path(config_dir) / "graph-build.json")] if graph_build else
            ["_agent_refresh"] if refresh else ["_agent_check"] if check else ["_agent_start", opencode])
    if lan_socket is not None:
        tail = ["_agent_lan", opencode, str(lan_socket)]
    if attach_socket is not None:
        tail = ["_agent_attach", opencode, str(attach_socket)]
    scoped_env = child_paths()
    if tool_path is not None:
        scoped_env["PATH"] = str(tool_path) + os.pathsep + os.environ.get("PATH", os.defpath)
    if interactive and project_root() is not None:
        # Defaults for native clients; nono remains the actual security boundary.
        # The broker returns verified archives for offline project-local installs.
        scoped_env.update(NPM_CONFIG_OFFLINE="true", NPM_CONFIG_IGNORE_SCRIPTS="true",
                          NPM_CONFIG_USERCONFIG="/dev/null", NPM_CONFIG_GLOBALCONFIG="/dev/null",
                          NPM_CONFIG_CACHE=str(cache / "npm-cache"), PIP_NO_INDEX="1",
                          PIP_ONLY_BINARY=":all:", PIP_CONFIG_FILE="/dev/null",
                          PIP_CACHE_DIR=str(cache / "pip-cache"))
    if qualification:
        scoped_env.update(HARNESS_QUALIFY_OPENCODE=opencode,
                          HARNESS_QUALIFY_TOOLS=json.dumps(sorted(agent.tools)),
                          HARNESS_QUALIFY_SOURCES=json.dumps(sorted(agent.package_sources) if package_socket else []),
                          HARNESS_QUALIFY_VISION=os.getenv("HARNESS_QUALIFY_VISION","0"))
    if package_socket is not None:
        scoped_env["HARNESS_PACKAGE_SOCKET"] = str(package_socket)
    if project_root() is not None and os.getenv("XDG_RUNTIME_DIR"):
        scoped_env["HARNESS_HOST_RUNTIME"] = os.environ["XDG_RUNTIME_DIR"]
    if project_root() is not None and cfg.intelligence.session_memory is not None and not (attach_socket or verification or graph_build or refresh):
        from .session_memory import scope_root
        scoped_env["XDG_DATA_HOME"] = str(scope_root(selection) / "opencode-data")
    command.extend([f"{name}={value}" for name, value in scoped_env.items()])
    command.extend([sys.executable, "-I", "-m", "modern_harness.cli", *tail])
    return command


def validate_launch(cfg, config_path, project, *, require_key=True):
    selection = project if isinstance(project, Selection) else single(project)
    # IPC mediation is not implied by --isolate net,loopback. Require the exact hardened
    # profile rather than silently accepting a less restrictive arbitrary profile.
    if cfg.agent.profile != "harness-opencode":
        raise ValueError("Managed agent must use the hardened harness-opencode nono profile")
    profile = Path(os.getenv("XDG_CONFIG_HOME", str(Path.home() / ".config"))) / "nono/profiles/harness-opencode.json"
    try:
        data = json.loads(profile.read_text())
    except FileNotFoundError as exc:
        raise ValueError("Install deployments/worker/nono-harness-opencode.json in ~/.config/nono/profiles/harness-opencode.json") from exc
    if (data.get("extends") != "nolabs-ai/opencode" or
        data.get("linux") != {"af_unix_mediation": "pathname"} or
        data.get("security") != {"capability_elevation": False} or
        set(data) != {"extends", "meta", "linux", "security"}):
        raise ValueError("Unexpected hardened nono profile; use the supplied profile without extra socket grants")
    trusted = [(config_path, "Worker config"), (profile, "nono profile"),
               (Path(__file__), "Harness Python installation"),
               (sys.prefix, "Harness Python environment"),
               (executable(cfg.agent.nono), "nono executable"),
               (executable(cfg.agent.executable), "OpenCode executable"),
               (deployment_state(), "Worker service state"), (state_dir(), "Session state")]
    if project_root() is not None:
        from .project_tools import resolve_tools
        from .project_registry import overlaps
        protected = (project_root().parent.parent, deployment_state().resolve(),
                     (Path.home() / ".cache/modern-harness").resolve())
        for name, tool in resolve_tools(cfg.agent.tools).items():
            if any(overlaps(tool, path) for path in protected):
                raise ValueError(f"Approved tool {name} overlaps private Harness runtime")
            trusted.append((tool, f"Approved development tool {name}"))
    if cfg.manages("strata"):
        trusted.append((executable(cfg.inference.executable), "Strata executable"))
    if cfg.deployment_host or project_root() is not None:
        from .credentials import FILES, key_path
        privileged = [key_path(n).resolve() for n in FILES if n != "HARNESS_API_KEY" or project_root() is not None]
        private_deploy = deployment_state().parent / "deploy"
        privileged.append(private_deploy.resolve())
        if cfg.privileged_socket:
            privileged.append(Path(cfg.privileged_socket).resolve())
        for path in privileged:
            trusted.append((path, "Privileged deployment state/credential"))
            if any(path.is_relative_to(Path(p).expanduser().resolve()) for p in cfg.agent.read):
                raise ValueError("Agent read grants must not expose privileged deployment state or credentials")
    if cfg.server.intelligence:
        from .credentials import key_path
        admin_file = key_path("HARNESS_GATEWAY_ADMIN_KEY").resolve()
        trusted.append((admin_file, "Gateway administrator credential"))
        if any(admin_file.is_relative_to(Path(p).expanduser().resolve()) for p in cfg.agent.read):
            raise ValueError("Agent read grants must not expose the gateway administrator credential")
    if cfg.agent.lan:
        for path in (cfg.agent.lan.tls_cert, cfg.agent.lan.tls_key):
            if path:
                trusted.append((path, "LAN TLS material"))
    for name, exporter in (("node-exporter", cfg.monitoring.node), ("gpu-exporter", cfg.monitoring.gpu)):
        if exporter.enabled and cfg.manages(name):
            trusted.append((executable(exporter.executable), "Exporter executable"))
    from .project_registry import overlaps
    registry_root = (deployment_state().parent / "projects-v1").resolve()
    if any(overlaps(Path(path).expanduser().resolve(), registry_root) for path in cfg.agent.read):
        raise ValueError("Agent read grants cannot expose the private project registry")
    if any(overlaps(c.root, registry_root) for c in selection.checkouts):
        raise ValueError("Checkout overlaps private project registry")
    if project_root() is not None:
        protected = (project_root().parent.parent, deployment_state().resolve(),
                     (Path.home() / ".cache/modern-harness").resolve())
        for grant in cfg.agent.read:
            if any(overlaps(Path(grant).expanduser().resolve(), path) for path in protected):
                raise ValueError("Project read grant overlaps private Harness state")
    base = global_config(cfg)
    if base is not None:
        if any(base.is_relative_to(c.root) for c in selection.checkouts):
            raise ValueError("Global OpenCode config must be outside every checkout; copy it to "
                             "~/.config/modern-harness and remove it from harness.toml or update agent.config")
        if not base.is_file():
            raise ValueError(f"Global OpenCode config not found: {base}")
        trusted.append((base, "Base OpenCode config"))
    # Native embedding weights must not overlap agent-writeable directories.
    if cfg.embedding.enabled and cfg.manages("embedding"):
        from .embedding_cache import cache_path
        weights = cache_path(cfg.embedding.cache_dir).resolve()
        for directory in (managed_cache(), *(c.root for c in selection.checkouts)):
            if weights.is_relative_to(directory) or directory.is_relative_to(weights):
                raise ValueError("Embedding cache must be outside approved checkouts and agent cache")
    # Neither the cache nor service state may overlap an approved checkout.
    cache = managed_cache()
    state = state_dir().resolve()
    for c in selection.checkouts:
        for directory in (cache, state):
            if directory.is_relative_to(c.root) or c.root.is_relative_to(directory):
                raise ValueError(f"Checkout overlaps managed cache/service state: {c.root}")
        for path, label in trusted:
            _outside_workspace(path, c.root, label)
    for path, label in trusted:
        _outside_workspace(path, cache, label)
    if state.is_relative_to(cache) or cache.is_relative_to(state):
        raise ValueError("Index cache must not overlap worker service state")
    if require_key and cfg.intelligence.semantic_navigation is not None:
        from .intelligence import validate_navigation
        validate_navigation(cfg.intelligence.semantic_navigation, selection, cache)
    if require_key and cfg.intelligence.session_memory is not None:
        from .session_memory import validate
        memory_parent = state_dir() / "session-memory"
        if any(memory_parent.is_relative_to(Path(p).expanduser().resolve()) for p in cfg.agent.read):
            raise ValueError("Read grants must not expose other workspace session memories")
        validate(cfg.intelligence.session_memory, selection, cache)
    if require_key and not os.environ.get("HARNESS_API_KEY"):
        raise ValueError("Export HARNESS_API_KEY before starting the agent")
    return selection


def runtime_env(*, with_key=False):
    names = {"PATH", "HOME", "USER", "LOGNAME", "SHELL", "TERM", "COLORTERM", "LANG",
                 "LC_ALL", "LC_CTYPE", "DISPLAY", "WAYLAND_DISPLAY", "XDG_RUNTIME_DIR",
                 "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME",
                 "SSL_CERT_FILE", "SSL_CERT_DIR"}
    if project_root() is not None:
        names.add("HARNESS_TOOL_EVENTS")
    if with_key:
        names.add("HARNESS_API_KEY")
    return {name: value for name, value in os.environ.items() if name in names}


def launch(cfg, config_path, project, *, check=False, lan=False, refresh_only=False, checkpoint_id=None, audit_callback=None, memory_callback=None, qualification=False, qualify_packages=False):
    if (qualification and (not check or project_root() is None)) or (qualify_packages and not qualification):
        raise ValueError("Invalid project qualification launch")
    if refresh_only and (check or lan):
        raise ValueError("Refresh-only is a distinct launch mode")
    if refresh_only and cfg.intelligence.session_memory is not None:
        cfg = cfg.model_copy(deep=True)
        cfg.intelligence.session_memory = None
    selection = validate_launch(cfg, config_path, project)
    root = selection.cwd
    key = os.environ.get("HARNESS_API_KEY")
    if not key:
        raise ValueError("Export HARNESS_API_KEY before starting the agent")
    # Trusted base is only read. No secret is written to generated JSON or passed in argv.
    base = {}
    source_path = global_config(cfg)
    if source_path is not None:
        with source_path.open() as source:
            base = json5.load(source, allow_duplicate_keys=False)
        if project_root() is not None:
            base = {name: value for name, value in base.items() if name in ("theme",)}
    folder = state_dir()
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    from .gateway_session import model_session, session_live_policy
    from .package_broker import serve_packages
    live_policy = session_live_policy(cfg, selection, enabled=not refresh_only,
                                      checkpoint=bool(checkpoint_id and not check), live_probe=check)
    check_live = check and live_policy is not None
    with (tempfile.TemporaryDirectory(prefix="agent-", dir=folder) as temp,
          serve_packages(cfg.agent.package_sources if project_root() is not None and (not (check or refresh_only) or qualify_packages) else ()) as package_socket,
          model_session(cfg, selection, managed_cache(), enabled=not refresh_only,
                        checkpoint_id=checkpoint_id if not check else None, audit_callback=audit_callback, live_probe=check_live) as model_key):
        config_dir = Path(temp)
        from .intelligence import prepare_session
        intelligence_path = prepare_session(cfg.intelligence, selection, config_dir, managed_cache())
        memory_path = memory_root = None
        if cfg.intelligence.session_memory is not None and not refresh_only:
            from .session_memory import prepare
            memory_path, memory_root = prepare(cfg.intelligence.session_memory, selection, managed_cache(), config_dir)
        generated = merged_config(base, cfg, config_dir, checkpoint=checkpoint_id is not None, live_policy=live_policy)
        if package_socket is not None:
            generated["mcp"]["servers"]["harness_knowledge"]["environment"].update(
                HARNESS_PACKAGE_SOCKET="{env:HARNESS_PACKAGE_SOCKET}",
                HARNESS_CACHE_DIR=str(managed_cache()))
        if project_root() is not None and not check and not refresh_only:
            from .tool_telemetry import install_open_code_plugin,JOURNAL_ENV
            install_open_code_plugin(config_dir,generated)
            if os.getenv(JOURNAL_ENV):
                for server in generated["mcp"]["servers"].values():
                    server.setdefault("environment",{})[JOURNAL_ENV]="{env:"+JOURNAL_ENV+"}"
        from .lifecycle_config import selected_visual_capture
        visual_spec = selected_visual_capture(cfg.intelligence.lifecycle, selection) if (
            checkpoint_id and not check and not refresh_only and cfg.server.intelligence) else None
        if visual_spec is not None:
            visual_path = config_dir / "visual-capture.json"
            visual_path.write_text(visual_spec.model_dump_json())
            visual_path.chmod(0o600)
            generated["mcp"]["servers"]["harness_knowledge"]["environment"]["HARNESS_VISUAL_CAPTURE_SPEC"] = str(visual_path)
        checks_path=None
        if project_root() is not None and (not check or qualification) and not refresh_only and os.getenv("HARNESS_PROJECT_CHECKS"):
            from .iteration_checks import ResolvedPolicy
            checks=ResolvedPolicy.model_validate_json(os.environ["HARNESS_PROJECT_CHECKS"])
            if checks.checks or checks.adaptive:
                checks_path=config_dir / "goal-checks.json"
                checks_path.write_text(checks.model_dump_json())
                checks_path.chmod(0o600)
                check_env=generated["mcp"]["servers"]["harness_knowledge"]["environment"]
                check_env["HARNESS_GOAL_CHECKS_SPEC"]=str(checks_path)
                if checks.adaptive or any(c.kind=="semantic" for c in checks.descriptors):
                    # No dependence on public research/visual search. Only the
                    # already scoped local model credential is forwarded.
                    check_env.update(HARNESS_GATEWAY_URL=cfg.server.gateway,HARNESS_MODEL_KEY="{env:HARNESS_MODEL_KEY}")
        file = config_dir / "opencode.json"
        file.write_text(json.dumps(generated, indent=2))
        file.chmod(0o600)
        # Only forward runtime/session variables and the harness key. Do not copy arbitrary
        # cloud/SSH credentials into the agent process environment.
        inherited = runtime_env(with_key=True)
        # V2 discovers configuration directories, including the native project
        # opencode.json(c) and AGENTS.md from cwd. Do not copy or replace them.
        # OPENCODE_CONFIG (single file) is not reliably consumed by V2 core.
        env = dict(inherited, OPENCODE_CONFIG_DIR=str(config_dir), HARNESS_URL=cfg.server.knowledge,
                   HARNESS_GATEWAY_URL=cfg.server.gateway,
                   HARNESS_CACHE_DIR=str(managed_cache()), HARNESS_WORKSPACE=selection.encode(),
                   HARNESS_INTELLIGENCE_CONFIG=str(intelligence_path),
                   HARNESS_TASK_CONTEXT="1" if cfg.intelligence.task_context else "0",
                   HARNESS_LEARNING="1" if cfg.intelligence.learning else "0",
                   HARNESS_REFRESH_INTERVAL=str(cfg.intelligence.refresh_interval_seconds),
                   HARNESS_PUBLIC_RESEARCH="1" if cfg.intelligence.public_research else "0",
                   HARNESS_PROJECT_NOTES=os.getenv("HARNESS_PROJECT_NOTES","1"),
                   HARNESS_PROJECT_GOAL_WORKFLOW=os.getenv("HARNESS_PROJECT_GOAL_WORKFLOW","0"),
                   HARNESS_CODE_GRAPH="1" if cfg.intelligence.code_graph else "0",
                   HARNESS_NAVIGATION="1" if cfg.intelligence.semantic_navigation is not None else "0")
        if qualification and checks_path is not None:
            env["HARNESS_GOAL_CHECKS_SPEC"]=str(checks_path)
        if memory_path is not None:
            env["HARNESS_FUNES_CONFIG"] = str(memory_path)
            env["XDG_DATA_HOME"] = str(memory_root / "opencode-data")
        if cfg.deployment_host or project_root() is not None:
            from .credentials import FILES, key_path
            env["HARNESS_PRIVATE_FILE_PROBES"] = json.dumps([str(key_path(n)) for n in FILES
                if (n != "HARNESS_API_KEY" or project_root() is not None) and key_path(n).exists()])
            if cfg.privileged_socket:
                env["HARNESS_EXTRA_IPC_PROBE"] = cfg.privileged_socket
        if cfg.server.intelligence and not refresh_only:
            from .credentials import key_path
            env["HARNESS_MODEL_KEY"] = model_key
            admin_file = key_path("HARNESS_GATEWAY_ADMIN_KEY")
            if admin_file.exists():
                env["HARNESS_ADMIN_FILE_PROBE"] = str(admin_file)
        if checkpoint_id is not None:
            env["HARNESS_CHECKPOINT_ID"] = checkpoint_id
            life = cfg.intelligence.lifecycle
            env["HARNESS_LEARN_CHECKPOINT"] = "1" if life.learn_on_exit else "0"
            env["HARNESS_RESEARCH_TOPIC_IDS"] = json.dumps([t.id for t in life.research.topics] if life.research else [])
        if live_policy is not None:
            env["HARNESS_LIVE_RESEARCH_ENABLED"] = "1"
            env["HARNESS_LIVE_RESEARCH_TIMEOUT"] = str(research_tool_timeout_seconds(live_policy.timeout_seconds))
        # A live host socket canary proves Unix IPC denial even on machines without
        # Docker or a session bus. No data are exchanged with the canary.
        from .session_memory import scope_canary
        from .project_runtime import isolation_canary
        with isolation_canary() as project_probes, tempfile.TemporaryDirectory(prefix="mh-ipc-", dir="/tmp") as canary_dir, socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as canary, scope_canary(memory_root) as memory_probe:
            path = str(Path(canary_dir) / "host.sock")
            canary.bind(path)
            canary.listen(1)
            env["HARNESS_IPC_CANARY"] = path
            if project_probes:
                env["HARNESS_PRIVATE_FILE_PROBES"] = json.dumps([
                    *json.loads(env.get("HARNESS_PRIVATE_FILE_PROBES", "[]")), *project_probes])
            if memory_probe:
                env["HARNESS_MEMORY_FILE_PROBE"] = memory_probe
            def memory_maintenance():
                if memory_path is None:
                    return None
                clean = runtime_env(with_key=False)
                clean.update(HARNESS_WORKSPACE=selection.encode(), HARNESS_CACHE_DIR=str(managed_cache()),
                             HARNESS_IPC_CANARY=path, HARNESS_MEMORY_FILE_PROBE=memory_probe)
                try:
                    command = sandbox_command(cfg, selection, config_dir, canary_path=path, memory_index=True, memory_probe=memory_probe)
                    result = subprocess.run(command, cwd=root, env=clean, stdout=subprocess.PIPE,
                                            timeout=780, check=True)
                    if len(result.stdout) > 16000:
                        raise ValueError("Session-memory report too large")
                    from .outcomes import SessionMemoryObservation
                    return SessionMemoryObservation.model_validate_json(result.stdout).model_dump()
                except (ValueError, OSError, subprocess.SubprocessError):
                    print("Session memory maintenance failed; existing memory preserved.", file=sys.stderr)
                    return {"status": "failed", "sessions": 0, "new_turns": 0, "edited_sessions": 0, "truncated": False}
            from .project_runtime import host_span
            if memory_path is not None and not check:
                with host_span("session_memory","recover") as span:
                    observation = memory_maintenance()
                    if observation and observation.get("status") == "failed":
                        span["outcome"]="failed"
            if refresh_only:
                return subprocess.call(sandbox_command(cfg, selection, config_dir, canary_path=path, refresh=True, memory_probe=memory_probe), cwd=root, env=env)
            with host_span("nono", "sandbox_lifetime") as sandbox_span, host_span(
                    "opencode", "qualification_probe" if qualification else "lan_lifetime" if lan else "cli_lifetime") as agent_span:
                if lan:
                    from .opencode_lan import run_lan, run_owned
                    if check or cfg.agent.lan is None:
                        raise ValueError("Configure [agent.lan]; --lan cannot be combined with --check")
                    # The sandbox owns its background indexer. LAN readiness and
                    # pairing no longer wait for the full initial source ingest.
                    code = run_owned(run_lan(cfg.agent.lan,
                        lambda bridge: sandbox_command(cfg, selection, config_dir, canary_path=path, lan_socket=bridge, memory_probe=memory_probe, package_socket=package_socket),
                        root, env, context={"worker": cfg.model_dump(mode="json"),
                                            "config_path": str(config_path),
                                            "workspace": selection.encode(), "cwd": str(root)}))
                else:
                    code = subprocess.call(sandbox_command(cfg, selection, config_dir, canary_path=path, check=check, memory_probe=memory_probe, package_socket=package_socket, qualification=qualification),
                                           cwd=root, env=env)
                if code:
                    sandbox_span["outcome"] = agent_span["outcome"] = "failed"
            if memory_path is not None and not check:
                with host_span("session_memory","index") as span:
                    observation = memory_maintenance()
                    if observation and observation.get("status") == "failed":
                        span["outcome"]="failed"
                if memory_callback is not None:
                    memory_callback(observation)
            return code


async def _mcp_check(package_results=None):
    """Real stdio handshake and scoped inventory through the very same sandbox."""
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    params = StdioServerParameters(command=sys.executable,
                                   args=["-I", "-m", "modern_harness.cli", "mcp"],
                                   env=dict(os.environ))
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = {t.name for t in (await session.list_tools()).tools}
            expected = TOOLS | ({"context_for_task"} if os.getenv("HARNESS_TASK_CONTEXT") == "1" else set())
            if os.getenv("HARNESS_PROJECT_GOAL_WORKFLOW") == "1":
                expected |= {"goal_status", "goal_progress"}
            if os.getenv("HARNESS_PROJECT_NOTES", "1") == "0":
                expected -= {"search_notes", "save_note"}
            if os.getenv("HARNESS_LEARNING") == "1":
                expected.add("approved_lessons")
            if os.getenv("HARNESS_PUBLIC_RESEARCH") == "1":
                expected.add("search_public_research")
            if os.getenv("HARNESS_LIVE_RESEARCH_ENABLED") == "1":
                expected.add("research_public_web")
            if os.getenv("HARNESS_CHECKPOINT_ID"):
                topics = json.loads(os.getenv("HARNESS_RESEARCH_TOPIC_IDS", "[]"))
                if os.getenv("HARNESS_LEARN_CHECKPOINT") == "1":
                    expected |= {"prepare_task", "checkpoint_task"}
                if topics:
                    expected |= {"prepare_task", "list_public_research_topics", "request_public_topic"}
            if os.getenv("HARNESS_GOAL_CHECKS_SPEC"):
                expected.add("goal_checks_status")
            if os.getenv("HARNESS_PACKAGE_SOCKET"):
                expected.add("fetch_public_package")
            if tools != expected:
                raise RuntimeError(f"Unexpected MCP tool catalogue: {sorted(tools)}")
            selection = decode(os.getenv("HARNESS_WORKSPACE"), Path.cwd())
            result = await session.call_tool("list_repositories", {})
            if result.isError:
                raise RuntimeError("MCP workspace inventory failed: " + str(result.content))
            for checkout in selection.checkouts:
                result = await session.call_tool("statistics", {"repository": checkout.name})
                if result.isError:
                    raise RuntimeError(f"MCP statistics failed for {checkout.name}: " + str(result.content))
            if package_results is not None:
                from .qualification import probe_packages
                package_results.extend(await probe_packages(session, json.loads(os.getenv("HARNESS_QUALIFY_SOURCES","[]"))))
            return sorted(tools)


def check_admin_file():
    """Test the actual private file's open permission; never read its content."""
    path = os.getenv("HARNESS_ADMIN_FILE_PROBE")
    if not path:
        return
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as exc:
        if exc.errno not in (errno.EACCES, errno.EPERM, errno.ENOENT):
            raise RuntimeError("Cannot establish that nono denied access to the gateway administrator credential") from None
    else:
        os.close(fd)
        raise RuntimeError("Sandbox can open the gateway administrator credential; refusing to run OpenCode")


def check_ipc():
    """Never send data to privileged daemons. A successful connect itself is a failure."""
    check_admin_file()
    probe = os.getenv("HARNESS_MEMORY_FILE_PROBE")
    for path in [*json.loads(os.getenv("HARNESS_PRIVATE_FILE_PROBES", "[]")), *([probe] if probe else [])]:
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except OSError as exc:
            if exc.errno not in (errno.ENOENT, errno.EPERM, errno.EACCES):
                raise RuntimeError("Cannot establish private host file isolation") from None
        else:
            os.close(fd)
            raise RuntimeError("Sandbox can open a private host file outside the selected scope")
    canary = os.environ.get("HARNESS_IPC_CANARY")
    if not canary:
        raise RuntimeError("Host IPC canary missing; start via harness agent/work")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(1)
        try:
            conn.connect(canary)
        except OSError as exc:
            if exc.errno not in (errno.EACCES, errno.EPERM):
                raise RuntimeError("Cannot establish that nono denied host Unix IPC") from exc
        else:
            raise RuntimeError("Sandbox connected to host IPC canary; refusing to run OpenCode")
    extra = os.getenv("HARNESS_EXTRA_IPC_PROBE")
    for path in (*privileged_ipc_paths(), *([Path(extra)] if extra else [])):
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
            conn.settimeout(1)
            try:
                conn.connect(str(path))
            except OSError:
                continue
            raise RuntimeError(f"Sandbox unexpectedly permits a privileged UNIX socket: {path}")


def check_inside():
    check_ipc()
    with client() as http:
        knowledge = request(http, "GET", "/knowledge/info")
    with client(os.environ["HARNESS_GATEWAY_URL"], os.getenv("HARNESS_MODEL_KEY")) as http:
        # Use full URL to retain the /v1 base path with all httpx versions.
        models = request(http, "GET", os.environ["HARNESS_GATEWAY_URL"].rstrip("/") + "/models")
    qualification = bool(os.getenv("HARNESS_QUALIFY_OPENCODE"))
    package_results=[] if qualification else None
    tools = asyncio.run(asyncio.wait_for(_mcp_check(package_results), timeout=240 if qualification else 120))
    executables=None
    if qualification:
        from .qualification import probe_executables
        executables=probe_executables(os.environ["HARNESS_QUALIFY_OPENCODE"],
                                     json.loads(os.environ["HARNESS_QUALIFY_TOOLS"]),
                                     Path(os.environ["OPENCODE_CONFIG_DIR"]) / "toolchain")
    memory = None
    if os.getenv("HARNESS_FUNES_CONFIG"):
        from .session_memory import load, MemoryReader
        data, _ = load(os.environ["HARNESS_FUNES_CONFIG"])
        memory = MemoryReader(data).status()
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client
        async def verify_memory():
            params = StdioServerParameters(command=sys.executable, args=["-I", "-m", "modern_harness.cli",
                        "_session_memory_mcp", os.environ["HARNESS_FUNES_CONFIG"]], env=dict(os.environ))
            async with stdio_client(params) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    names = {t.name for t in (await session.list_tools()).tools}
                    if names != {"recall", "get", "status"}:
                        raise RuntimeError("Unexpected session memory tools")
                    return sorted(names)
        memory["tools"] = asyncio.run(asyncio.wait_for(verify_memory(), timeout=120))
    from .intelligence import session_settings, NAVIGATION_TOOLS
    navigation = None
    if session_settings().get("semantic_navigation"):
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client
        async def verify_navigation():
            params = StdioServerParameters(command=sys.executable, args=["-I", "-m", "modern_harness.cli",
                        "_semantic_navigation", os.environ["HARNESS_INTELLIGENCE_CONFIG"]], env=dict(os.environ))
            async with stdio_client(params) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    names = {t.name for t in (await session.list_tools()).tools}
                    if names != NAVIGATION_TOOLS:
                        raise RuntimeError("Unexpected navigation MCP tools")
                    return sorted(names)
        navigation = asyncio.run(asyncio.wait_for(verify_navigation(), timeout=360))
    graph = None
    if session_settings().get("code_graph"):
        from .code_graph import TOOLS as GRAPH_TOOLS
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client
        async def verify_graph():
            params = StdioServerParameters(command=sys.executable,
                args=["-I", "-m", "modern_harness.cli", "_code_graph"], env=dict(os.environ))
            async with stdio_client(params) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    names = {t.name for t in (await session.list_tools()).tools}
                    if names != GRAPH_TOOLS:
                        raise RuntimeError("Unexpected graph MCP tools")
                    result = await session.call_tool("graph_status", {})
                    if result.isError:
                        raise RuntimeError("Graph status failed")
                    return {"tools": sorted(names), "status": result.structuredContent}
        graph = asyncio.run(asyncio.wait_for(verify_graph(), timeout=120))
    if qualification:
        vision=None
        if os.getenv("HARNESS_QUALIFY_VISION")=="1":
            from .iteration_checks import ResolvedPolicy,MAX_CONFIG
            from .vision_probe import probe,capture_challenge
            from .tool_telemetry import observe
            from functools import partial
            spec=Path(os.environ["HARNESS_GOAL_CHECKS_SPEC"])
            if spec.stat().st_size>MAX_CONFIG:
                raise ValueError("Invalid vision qualification configuration")
            adaptive=ResolvedPolicy.model_validate_json(spec.read_bytes()).adaptive
            if adaptive is None:
                raise ValueError("Adaptive visual capability is not enrolled")
            with observe("browser","vision_grounding") as span:
                vision=asyncio.run(probe(os.environ["HARNESS_GATEWAY_URL"],os.environ["HARNESS_MODEL_KEY"],
                    adaptive.alias,timeout=90,trust_env=True,
                    capture=partial(capture_challenge,root=Path.cwd(),chromium=adaptive.chromium)))
                if not vision["image_grounding_verified"]:
                    span["outcome"]="failed"
        print(json.dumps({"sandbox_check":"passed","knowledge":"reachable",
                          "gateway_models":[m["id"] for m in models["data"]],"mcp_tools":tools,
                          "executables":executables,"packages":package_results,
                          **({"vision":vision} if vision is not None else {}),
                          "note":"No OpenCode conversation or coding inference was executed. "+("Browser-to-model image grounding only; semantic quality remains unverified." if vision is not None else "No browser rendering was executed.")}, indent=2))
        if (not all(row["status"]=="passed" for row in [*executables,*package_results])
                or (vision is not None and not vision["image_grounding_verified"])):
            raise RuntimeError("One or more approved tool/package/vision probes failed")
        return
    print(json.dumps({"knowledge": knowledge, "gateway_models": [m["id"] for m in models["data"]],
                      "mcp_tools": tools, "session_memory": memory, "semantic_navigation_tools": navigation, "code_graph": graph, "workspace": decode(os.getenv("HARNESS_WORKSPACE"), Path.cwd()).as_dict(),
                      "sandbox_check": "passed"}, indent=2))


def start_inside(agent):
    check_ipc()
    from .intelligence import session_settings
    settings = session_settings()
    if not settings.get("auto_index"):
        os.execv(agent, [agent, "--standalone"])
    from .index_watch import owned_watcher
    # The foreground child shares the TUI's process group. On return or
    # Ctrl-C, the owned watcher is always reaped.
    with owned_watcher(True):
        raise SystemExit(subprocess.call([agent, "--standalone"]))
