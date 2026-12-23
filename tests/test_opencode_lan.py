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


def test_hostname_resolved_once_and_checked_against_private_subnet(monkeypatch):
    cfg = AgentLan(bind="compute.example.internal", allow_from="192.168.10.0/24", allow_http=True)
    queries = []
    def resolver(host, port, family, kind):
        queries.append((host, port, family, kind))
        return [(family, kind, 6, "", ("192.168.10.5", port))] * 2
    monkeypatch.setattr("modern_harness.worker_config.socket.getaddrinfo", resolver)
    assert not queries  # no lookup while loading TOML
    ip = cfg.resolve_bind()
    assert ip == "192.168.10.5"
    assert cfg.url_for(ip) == "http://192.168.10.5:4096"
    assert len(queries) == 1
    for addresses in (["192.168.10.5", "192.168.10.6"], ["192.168.11.5"], ["127.0.0.1"], []):
        monkeypatch.setattr("modern_harness.worker_config.socket.getaddrinfo", lambda *args: [
            (2, 1, 6, "", (ip, 4096)) for ip in addresses])
        with pytest.raises(ValueError):
            cfg.resolve_bind()


def test_terminal_sandbox_no_egress_or_gateway_credentials(monkeypatch, tmp_path):
    from modern_harness.worker_agent import runtime_env
    cfg = WorkerConfig.model_validate({"server": {"host": "nas.example.internal"}, "agent": {}})
    monkeypatch.setattr("modern_harness.worker_agent.executable", lambda name: "/usr/bin/" + name)
    monkeypatch.setattr("modern_harness.worker_agent.managed_cache", lambda: tmp_path / "cache")
    selection = Selection("app", (Checkout("app", tmp_path / "app", "write"),))
    endpoint = tmp_path / "session" / "private.sock"
    argv = sandbox_command(cfg, selection, tmp_path / "config",
                           canary_path=tmp_path / "canary", attach_socket=endpoint)
    assert argv[argv.index("--isolate") + 1] == "net,loopback"
    assert "--block-net" in argv and "--allow-domain" not in argv
    assert [argv[i+1] for i, a in enumerate(argv) if a == "--allow-unix-socket"] == [str(endpoint)]
    assert str(tmp_path / "cache") not in argv
    assert argv[-3:] == ["_agent_attach", "/usr/bin/opencode", str(endpoint)]
    monkeypatch.setenv("HARNESS_API_KEY", "not-for-client")
    monkeypatch.setenv("OPENAI_API_KEY", "also-not-for-client")
    assert "HARNESS_API_KEY" not in runtime_env()
    assert "OPENAI_API_KEY" not in runtime_env(with_key=True)


@pytest.mark.parametrize("broken", [None, "unauthenticated", "replay", "token"])
def test_frontend_checks_pair_token_and_replay(broken):
    pair_state = set()
    admin = "Basic " + base64.b64encode(b"opencode:admin-password").decode()
    token = "Basic " + base64.b64encode(b"opencode:paired-token").decode()

    def private(request):
        assert request.headers.get("authorization") == admin
        if request.url.path == "/api/pair":
            pair_state.add("native-one-time-code")
            return httpx.Response(200, json={"code": "native-one-time-code"})
        return httpx.Response(404)

    def public(request):
        auth = request.headers.get("authorization")
        assert auth != admin  # secret never sent through LAN
        if request.url.path == "/auth/connect/native-one-time-code":
            if "native-one-time-code" not in pair_state and broken != "replay":
                return httpx.Response(401)
            pair_state.discard("native-one-time-code")
            assert request.headers.get("accept") == "application/json"
            return httpx.Response(200, json={"token": "paired-token"})
        if auth == token:
            return httpx.Response(401 if broken == "token" else 200)
        return httpx.Response(200 if broken == "unauthenticated" else 401)

    with httpx.Client(transport=httpx.MockTransport(private), base_url="http://localhost",
                      auth=("opencode", "admin-password")) as p, httpx.Client(
        transport=httpx.MockTransport(public), base_url="http://192.168.10.5:4096") as f:
        if broken:
            with pytest.raises(RuntimeError):
                lan.frontend_checks(p, f, "http://192.168.10.5:4096")
        else:
            assert lan.frontend_checks(p, f, "http://192.168.10.5:4096") == {
                "unauthenticated": "rejected", "pairing": "redeemed",
                "session_api": "authenticated", "replay": "rejected"}
            assert not pair_state


def test_shutdown_with_active_stream_closes_both_ends():
    async def verify():
        relay = lan.HostRelay(limit=1)
        bridge_server = await asyncio.start_server(relay.accept_bridge, "127.0.0.1", 0)
        client_server = await asyncio.start_server(relay.accept_client, "127.0.0.1", 0)
        upstream, bridge_writer = await asyncio.open_connection("127.0.0.1", bridge_server.sockets[0].getsockname()[1])
        address = client_server.sockets[0].getsockname()
        reader, writer = await asyncio.open_connection(*address)
        try:
            assert await upstream.readexactly(1) == lan.START
            bridge_writer.write(lan.READY + b"stream")
            await bridge_writer.drain()
            assert await reader.readexactly(6) == b"stream"
            # Shutdown while both directions are deliberately still open.
            await lan.close_listeners([bridge_server, client_server], relay.shutdown)
            assert await reader.read() == b""
            assert await upstream.read() == b""
            assert not relay.bridges and not relay.clients
            with pytest.raises(OSError):
                await asyncio.open_connection(*address)
        finally:
            await lan.close(writer)
            await lan.close(bridge_writer)
            await lan.close_listeners([bridge_server, client_server], relay.shutdown)
    asyncio.run(asyncio.wait_for(verify(), 10))


def test_signal_lifecycle_unwinds(tmp_path):
    import signal
    import select
    import subprocess
    import sys
    script = """
import asyncio
from modern_harness.opencode_lan import run_owned
async def main():
    try:
        print("ready", flush=True)
        await asyncio.Event().wait()
    finally:
        print("cleaned", flush=True)
raise SystemExit(run_owned(main()))
"""
    proc = subprocess.Popen([sys.executable, "-c", script], stdout=subprocess.PIPE, text=True)
    try:
        assert select.select([proc.stdout], [], [], 10)[0]
        assert proc.stdout.readline().strip() == "ready"
        proc.send_signal(signal.SIGTERM)
        out, _ = proc.communicate(timeout=10)
        assert proc.returncode == 143
        assert out.strip() == "cleaned"
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()


def test_attach_terminal_uses_existing_server_and_does_not_stop_it(monkeypatch, tmp_path):
    from modern_harness import opencode_attach as attach
    import sys
    # In this executor Unix sockets may be unavailable. Exercise the same
    # client byte-relay on TCP, adapting only the connect syscall in this test.
    fake_tui = tmp_path / "opencode"
    fake_tui.write_text(f"""#!{sys.executable}
import os, sys, urllib.request, base64
assert sys.argv[1] == "--server"
assert "HARNESS_API_KEY" not in os.environ
auth = "Basic " + base64.b64encode(("opencode:" + os.environ["OPENCODE_PASSWORD"]).encode()).decode()
request = urllib.request.Request(sys.argv[2] + "/api/info", headers={{"Authorization": auth}})
assert urllib.request.urlopen(request, timeout=5).read() == b"same-server"
""")
    fake_tui.chmod(0o700)
    monkeypatch.setenv("OPENCODE_PASSWORD", "test-password")
    monkeypatch.delenv("HARNESS_API_KEY", raising=False)

    async def verify():
        async def handler(reader, writer):
            try:
                raw = await reader.readuntil(b"\r\n\r\n")
                assert b"authorization: basic " in raw.lower()
                writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 11\r\nConnection: close\r\n\r\nsame-server")
                await writer.drain()
            finally:
                await lan.close(writer)
        server = await asyncio.start_server(handler, "127.0.0.1", 0)
        address = server.sockets[0].getsockname()
        async def unix_connection(path):
            assert path == "/private/session.sock"
            return await asyncio.open_connection(*address)
        monkeypatch.setattr(attach.asyncio, "open_unix_connection", unix_connection)
        try:
            assert await attach.attach_inside(str(fake_tui), "/private/session.sock") == 0
            assert server.is_serving()  # terminal exit does not stop existing server
        finally:
            server.close()
            await server.wait_closed()
    asyncio.run(asyncio.wait_for(verify(), 15))


def test_real_unix_lan_lifecycle_and_attachment(monkeypatch, tmp_path):
    """Run real AF_UNIX + TCP + child processes on Linux CI, no installed OpenCode/nono."""
    import os
    import socket
    import sys
    from modern_harness import opencode_attach as attach

    # Probe the environment explicitly; not all restricted executors permit AF_UNIX.
    try:
        with socket.socket(socket.AF_UNIX) as probe:
            probe.bind(str(tmp_path / "probe.sock"))
    except PermissionError:
        pytest.skip("Executor does not permit creating Unix sockets")

    class LoopbackFixture:
        # Test-only fixed-loopback endpoint, not a bypass of production validation.
        tls_cert = None
        allow_from = "127.0.0.0/8"
        port = 0

        def resolve_bind(self):
            return "127.0.0.1"

        def url_for(self, bind_ip, actual_port):
            return f"http://{bind_ip}:{actual_port}"

    monkeypatch.setattr(lan, "state_dir", lambda: tmp_path / "state")
    fake = Path(__file__).with_name("fake_opencode_lan.py").resolve()
    fake_tui = tmp_path / "opencode"
    fake_tui.write_text(f"""#!{sys.executable}
import os, sys, urllib.request, base64, json
assert sys.argv[1] == "--server"
auth = "Basic " + base64.b64encode(("opencode:" + os.environ["OPENCODE_PASSWORD"]).encode()).decode()
request = urllib.request.Request(sys.argv[2] + "/api/session", headers={{"Authorization": auth}})
assert json.load(urllib.request.urlopen(request, timeout=5)) == [{{"id": "same-session"}}]
""")
    fake_tui.chmod(0o700)

    async def verify():
        ready = asyncio.Event()
        procs = []
        real_spawn = lan.spawn_owned
        async def record_spawn(*argv, **kwargs):
            proc = await real_spawn(*argv, **kwargs)
            procs.append(proc)
            return proc
        monkeypatch.setattr(lan, "show_pair", lambda url, code: ready.set())
        monkeypatch.setattr(lan, "spawn_owned", record_spawn)
        task = asyncio.create_task(lan.run_lan(LoopbackFixture(),
            lambda sock: [sys.executable, str(fake), sock],
            Path.cwd(), dict(os.environ), context={"test": True}))
        waiter = asyncio.create_task(ready.wait())
        writer = None
        try:
            done, _ = await asyncio.wait([task, waiter], return_when=asyncio.FIRST_COMPLETED, timeout=30)
            if task in done:
                task.result()
                pytest.fail("LAN server exited before readiness")
            assert waiter in done
            session = lan.active_session()
            with pytest.raises(ValueError, match="already running"):
                await lan.run_lan(LoopbackFixture(), lambda _: [], Path.cwd(), {}, context={})

            def do_check():
                with lan.private_client(session) as private, httpx.Client(
                    base_url=session["url"], trust_env=False, timeout=5
                ) as public:
                    return lan.frontend_checks(private, public, session["url"])
            assert (await asyncio.to_thread(do_check))["replay"] == "rejected"

            monkeypatch.setenv("OPENCODE_PASSWORD", session["password"])
            assert await attach.attach_inside(str(fake_tui), session["private"]) == 0
            assert not task.done()
            port = int(session["url"].rsplit(":", 1)[1])
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            auth = base64.b64encode(("opencode:" + session["password"]).encode())
            writer.write(b"GET /stream HTTP/1.1\r\nHost: localhost\r\nAuthorization: Basic " + auth + b"\r\n\r\n")
            await writer.drain()
            await reader.readuntil(b"\r\n\r\n")
            assert await reader.readuntil(b"\n\n") == b"data: active\n\n"
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert await reader.read() == b""
            assert len(procs) == 1 and procs[0].returncode == 143  # SIGTERM cleanup, not SIGKILL
            assert not (lan.private_folder() / "session.json").exists()
            with pytest.raises(ValueError, match="No active"):
                lan.active_session()
            with pytest.raises(OSError):
                await asyncio.open_connection("127.0.0.1", port)
        finally:
            waiter.cancel()
            task.cancel()
            await asyncio.gather(waiter, task, return_exceptions=True)
            if writer:
                await lan.close(writer)

    asyncio.run(asyncio.wait_for(verify(), 45))


def test_stale_session_is_not_used(monkeypatch, tmp_path):
    monkeypatch.setattr(lan, "state_dir", lambda: tmp_path)
    lan.write_session(lan.private_folder() / "session.json",
                      {"version": 1, "password": "stale"})
    with pytest.raises(ValueError, match="No active"):
        lan.active_session()


def test_tls_context_requires_trusted_ip_certificate(tmp_path):
    import shutil
    import ssl
    import subprocess
    openssl = shutil.which("openssl")
    if not openssl:
        pytest.skip("OpenSSL command not installed")
    cert = tmp_path / "cert.pem"
    key = tmp_path / "key.pem"
    subprocess.run([openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                    "-subj", "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1",
                    "-keyout", str(key), "-out", str(cert)],
                   check=True, capture_output=True, timeout=15)
    tls = lan.tls_context(SimpleNamespace(tls_cert=str(cert), tls_key=str(key)))

    async def verify():
        async def handler(reader, writer):
            try:
                assert await reader.readexactly(4) == b"ping"
                writer.write(b"pong")
                await writer.drain()
            finally:
                await lan.close(writer)

        server = await asyncio.start_server(handler, "127.0.0.1", 0, ssl=tls, ssl_handshake_timeout=3)
        address = server.sockets[0].getsockname()
        try:
            with pytest.raises(ssl.SSLCertVerificationError):
                await asyncio.open_connection(*address, ssl=ssl.create_default_context())
            reader, writer = await asyncio.open_connection(*address, ssl=ssl.create_default_context(cafile=str(cert)))
            try:
                writer.write(b"ping")
                await writer.drain()
                assert await reader.readexactly(4) == b"pong"
            finally:
                await lan.close(writer)
        finally:
            server.close()
            await server.wait_closed()

    asyncio.run(asyncio.wait_for(verify(), 10))
