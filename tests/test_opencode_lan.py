import asyncio
import base64
import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from modern_harness import opencode_lan as lan
from modern_harness.worker_config import AgentLan, WorkerConfig
from modern_harness.worker_agent import sandbox_command
from modern_harness.workspaces import Selection, Checkout


def test_lan_opt_in_and_explicit_private_subnet():
    cfg = {"bind": "192.168.10.5", "allow_from": "192.168.10.0/24", "allow_http": True}
    assert AgentLan(**cfg).url == "http://192.168.10.5:4096"
    for overrides in ({"bind": "0.0.0.0"}, {"bind": "127.0.0.1"}, {"bind": "8.8.8.8"},
                      {"allow_from": "0.0.0.0/0"}, {"allow_from": "192.168.11.0/24"},
                      {"allow_http": False}, {"tls_cert": "/example/cert.pem"}):
        with pytest.raises(ValueError):
            AgentLan(**(cfg | overrides))
    assert AgentLan(**(cfg | {"allow_http": False, "tls_cert": "/example/cert.pem",
                             "tls_key": "/example/key.pem"})).url.startswith("https:")


def test_lan_preserves_network_namespace_and_only_grants_bridge_socket(monkeypatch, tmp_path):
    cfg = WorkerConfig.model_validate({"server": {"host": "nas.example.internal"}, "agent": {}})
    monkeypatch.setattr("modern_harness.worker_agent.executable", lambda name: "/usr/bin/" + name)
    monkeypatch.setattr("modern_harness.worker_agent.managed_cache", lambda: tmp_path / "cache")
    selection = Selection("app", (Checkout("app", tmp_path / "app", "write"),))
    bridge = tmp_path / "host" / "bridge.sock"
    canary = tmp_path / "canary.sock"
    argv = sandbox_command(cfg, selection, tmp_path / "config", canary_path=canary, lan_socket=bridge)
    assert argv[argv.index("--isolate") + 1] == "net,loopback"
    assert [argv[i+1] for i, a in enumerate(argv) if a == "--allow-unix-socket"] == [str(bridge)]
    assert not any(a in argv for a in ("--open-port", "--listen-port", "--allow-unix-socket-bind"))
    assert argv[-3:] == ["_agent_lan", "/usr/bin/opencode", str(bridge)]
    assert str(bridge.parent) not in argv


def test_native_qr_envelope():
    assert json.loads(lan.pairing_payload("http://192.168.10.5:4096", "code_ABC-123")) == {
        "urls": ["http://192.168.10.5:4096"], "code": "code_ABC-123"}
    with pytest.raises(ValueError):
        lan.pairing_payload("http://192.168.10.5:4096", "bad/code")


@pytest.mark.parametrize("unauthorized", [401, 200])
def test_pairing_minted_on_verified_server_and_requires_auth(unauthorized):
    seen = []
    auth = "Basic " + base64.b64encode(b"opencode:test-password").decode()

    def handler(request):
        seen.append((request.method, request.url.path, request.headers.get("authorization")))
        if request.headers.get("authorization") != auth:
            return httpx.Response(unauthorized)
        if request.url.path == "/api/pair":
            return httpx.Response(200, json={"code": "test-native-code"})
        return httpx.Response(200, json={"urls": ["http://127.0.0.1:4096"]})

    async def verify():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler),
                                     base_url="http://localhost") as client:
            return await lan.verify_server(client, SimpleNamespace(returncode=None), "test-password")

    if unauthorized == 200:
        with pytest.raises(RuntimeError, match="unauthenticated"):
            asyncio.run(verify())
        assert not any(path == "/api/pair" and header == auth for _, path, header in seen)
    else:
        assert asyncio.run(verify()) == "test-native-code"
        assert ("POST", "/api/pair", auth) in seen
        assert ("GET", "/api/session", None) in seen
        assert ("POST", "/api/pair", None) in seen


@pytest.mark.parametrize("unix", [False, True])
def test_full_byte_relay_and_half_close(monkeypatch, tmp_path, unix):
    """Exercise the same daemon/bridge implementation, Unix transport where supported."""
    async def verify():
        payload = b"streaming" * 32768
        async def target(reader, writer):
            try:
                assert await reader.read() == payload
                writer.write(payload[::-1])
                await writer.drain()
                writer.write_eof()
            finally:
                await lan.close(writer)

        backend = await asyncio.start_server(target, "127.0.0.1", 0)
        monkeypatch.setattr(lan, "INNER_PORT", backend.sockets[0].getsockname()[1])
        host = lan.HostRelay(limit=1)
        path = str(tmp_path / "bridge.sock")
        bridge_server = client_server = None
        bridge = client = None
        worker = None
        try:
            if unix:
                try:
                    bridge_server = await asyncio.start_unix_server(host.accept_bridge, path)
                except PermissionError:
                    pytest.skip("Executor does not permit creating Unix sockets")
                br, bridge = await asyncio.open_unix_connection(path)
            else:
                bridge_server = await asyncio.start_server(host.accept_bridge, "127.0.0.1", 0)
                br, bridge = await asyncio.open_connection("127.0.0.1", bridge_server.sockets[0].getsockname()[1])
            worker = asyncio.create_task(lan.bridge_connection(br, bridge))
            client_server = await asyncio.start_server(host.accept_client, "127.0.0.1", 0)
            reader, client = await asyncio.open_connection("127.0.0.1", client_server.sockets[0].getsockname()[1])
            client.write(payload)
            await client.drain()
            client.write_eof()
            assert await reader.read() == payload[::-1]
            await worker
        finally:
            if worker is not None:
                worker.cancel()
                await asyncio.gather(worker, return_exceptions=True)
            for writer in (client, bridge):
                if writer:
                    await lan.close(writer)
            for server in (client_server, bridge_server, backend):
                if server:
                    server.close()
                    await server.wait_closed()
            await host.shutdown()

    asyncio.run(asyncio.wait_for(verify(), 10))


def test_session_metadata_private(tmp_path):
    path = tmp_path / "session.json"
    lan.write_session(path, {"password": "test"})
    assert path.stat().st_mode & 0o777 == 0o600
    assert lan.read_session(path) == {"password": "test"}
    path.chmod(0o644)
    with pytest.raises(ValueError):
        lan.read_session(path)
