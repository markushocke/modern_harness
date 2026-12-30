"""A separate sandboxed OpenCode TUI, attached to the existing foreground server.

No new OpenCode server is started on the host. A client-side loopback listener
inside the TUI's own isolated namespace relays only to the session's private
Unix frontend. The client receives the OpenCode credential, not the gateway key.
"""
import asyncio
import os
from pathlib import Path
import socket
import tempfile

import httpx

from .opencode_lan import (MAX_CONNECTIONS, active_session, private_client,
                           close, relay, close_listeners, spawn_owned,
                           stop_process, run_owned)
from .worker_agent import sandbox_command, runtime_env, validate_launch
from .worker_config import WorkerConfig
from .project_runtime import state_dir
from .workspaces import decode


class ClientRelay:
    def __init__(self, path, limit=MAX_CONNECTIONS):
        self.path = path
        self.limit = limit
        self.clients = set()
        self.closed = False

    async def accept(self, reader, writer):
        if self.closed or len(self.clients) >= self.limit:
            await close(writer)
            return
        task = asyncio.current_task()
        self.clients.add(task)
        upstream = None
        try:
            upstream_reader, upstream = await asyncio.wait_for(
                asyncio.open_unix_connection(self.path), 5)
            await relay(reader, writer, upstream_reader, upstream)
        except (OSError, EOFError, asyncio.TimeoutError):
            pass
        finally:
            if upstream is not None:
                await close(upstream)
            await close(writer)
            self.clients.discard(task)

    async def shutdown(self):
        self.closed = True
        tasks = list(self.clients)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def server_alive(client, url, password):
    response = await client.get(url + "/api/info", auth=("opencode", password), timeout=5)
    if not response.is_success:
        raise RuntimeError("The active OpenCode LAN session rejected the terminal connection")


async def monitor(client, url, password):
    # A transport liveness check, not a second background service. Failure
    # stops only this terminal; it never falls back to another server.
    while True:
        await asyncio.sleep(2)
        try:
            await server_alive(client, url, password)
        except (httpx.HTTPError, RuntimeError):
            raise RuntimeError("The sandboxed OpenCode LAN server disconnected") from None


async def attach_inside(agent, path):
    password = os.environ.get("OPENCODE_PASSWORD")
    if not password:
        raise ValueError("Missing active OpenCode server credential")
    frontend = ClientRelay(path)
    listener = await asyncio.start_server(frontend.accept, "127.0.0.1", 0)
    url = f"http://127.0.0.1:{listener.sockets[0].getsockname()[1]}"
    proc = None
    tasks = []
    try:
        async with httpx.AsyncClient(trust_env=False) as http:
            await server_alive(http, url, password)
            proc = await spawn_owned(agent, "--server", url)
            tasks = [asyncio.create_task(proc.wait()),
                     asyncio.create_task(monitor(http, url, password))]
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            if tasks[0] in done:
                return tasks[0].result()
            tasks[1].result()
            raise RuntimeError("Unexpected OpenCode terminal monitor exit")
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        try:
            if proc is not None:
                await stop_process(proc)
        finally:
            await close_listeners([listener], frontend.shutdown)


def attach():
    session = active_session()
    context = session.get("context")
    if not isinstance(context, dict) or set(context) != {"worker", "config_path", "workspace", "cwd"}:
        raise ValueError("Restart the LAN session with this Harness version")
    # Use the running server's approved checkout set, never the caller's cwd
    # or a newly edited workspace configuration. Revalidate trusted host paths.
    cfg = WorkerConfig.model_validate(context["worker"])
    selection = decode(context["workspace"], Path(context["cwd"]))
    validate_launch(cfg, Path(context["config_path"]), selection, require_key=False)
    with private_client(session) as client:
        response = client.get("/api/info")
        if not response.is_success:
            raise RuntimeError("The active LAN server rejected the terminal credential")

    folder = state_dir()
    from .project_runtime import isolation_canary
    with isolation_canary() as probes, tempfile.TemporaryDirectory(prefix="attach-", dir=folder) as temp:
        config_dir = Path(temp)
        # Native server owns providers/MCP, so the client needs no copy of
        # the generated provider config or gateway/API-key environment.
        file = config_dir / "opencode.json"
        file.write_text("{}")
        file.chmod(0o600)
        env = dict(runtime_env(), OPENCODE_CONFIG_DIR=str(config_dir),
                   OPENCODE_PASSWORD=session["password"])
        with tempfile.TemporaryDirectory(prefix="mh-attach-ipc-", dir="/tmp") as canary_dir, socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as canary:
            path = str(Path(canary_dir) / "host.sock")
            canary.bind(path)
            canary.listen(1)
            env["HARNESS_IPC_CANARY"] = path
            if probes:
                import json
                from .credentials import FILES, key_path
                env["HARNESS_PRIVATE_FILE_PROBES"] = json.dumps([
                    *probes, *(str(key_path(n)) for n in FILES if key_path(n).exists())])
            command = sandbox_command(cfg, selection, config_dir, canary_path=path,
                                      attach_socket=session["private"])

            async def run():
                proc = await spawn_owned(*command, cwd=selection.cwd, env=env)
                try:
                    return await proc.wait()
                finally:
                    await stop_process(proc)

            return run_owned(run())
