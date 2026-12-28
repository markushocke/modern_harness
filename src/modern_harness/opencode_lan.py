"""Opt-in OpenCode LAN frontend. The only sandbox grant is a session Unix socket.

The sandbox dials that socket; the host never dials a path controlled by the
sandbox. Each connection is paired with an already accepted client. No remote
destination, command, credential forwarding or arbitrary tunneling is supported.
"""
import asyncio
import contextlib
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import signal
import ssl
import stat
import tempfile

import httpx
from filelock import FileLock, Timeout

from .worker_services import state_dir
from .network_bind import require_local_ipv4

INNER_PORT = 4096
MAX_CONNECTIONS = 16
START = b"\x01"
READY = b"\x02"


async def close(writer):
    writer.close()
    with contextlib.suppress(OSError, asyncio.TimeoutError):
        await asyncio.wait_for(writer.wait_closed(), 2)


async def relay(a_reader, a_writer, b_reader, b_writer):
    """Bounded-buffer TCP/Unix byte relay, including streaming and half-closes."""
    async def pump(reader, writer):
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()
        if writer.can_write_eof():
            writer.write_eof()
            await writer.drain()
        else:
            writer.close()

    tasks = [asyncio.create_task(pump(a_reader, b_writer)),
             asyncio.create_task(pump(b_reader, a_writer))]
    try:
        await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


class HostRelay:
    def __init__(self, limit=MAX_CONNECTIONS):
        self.limit = limit
        self.idle = asyncio.Queue(maxsize=limit)
        self.bridges = set()
        self.clients = set()
        self.closed = False

    def accept_bridge(self, reader, writer):
        # The socket is owner-only and generated freshly outside agent write paths.
        if self.closed or len(self.bridges) >= self.limit:
            writer.close()
            return
        self.bridges.add(writer)
        self.idle.put_nowait((reader, writer))

    async def accept_client(self, reader, writer):
        if self.closed or len(self.clients) >= self.limit:
            await close(writer)
            return
        task = asyncio.current_task()
        self.clients.add(task)
        upstream = None
        try:
            async with asyncio.timeout(10):
                while True:
                    upstream_reader, upstream = await self.idle.get()
                    if upstream_reader.at_eof() or upstream.is_closing():
                        self.bridges.discard(upstream)
                        await close(upstream)
                        upstream = None
                        continue
                    upstream.write(START)
                    await upstream.drain()
                    if await upstream_reader.readexactly(1) != READY:
                        raise ConnectionError("Unexpected bridge acknowledgment")
                    break
            await relay(reader, writer, upstream_reader, upstream)
        except (OSError, EOFError, asyncio.TimeoutError):
            pass
        finally:
            if upstream is not None:
                self.bridges.discard(upstream)
                await close(upstream)
            await close(writer)
            self.clients.discard(task)

    async def shutdown(self):
        self.closed = True
        tasks = list(self.clients)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await asyncio.gather(*(close(w) for w in self.bridges), return_exceptions=True)
        self.bridges.clear()
        while not self.idle.empty():
            self.idle.get_nowait()


async def bridge_connection(reader, bridge):
    target = None
    try:
        if await reader.readexactly(1) != START:
            raise ConnectionError("Unexpected bridge start")
        target_reader, target = await asyncio.open_connection("127.0.0.1", INNER_PORT)
        bridge.write(READY)
        await bridge.drain()
        await relay(reader, bridge, target_reader, target)
    finally:
        if target:
            await close(target)


async def bridge_worker(path):
    """Executed inside nono. Never connect to a caller-supplied IP or port."""
    while True:
        bridge = None
        try:
            reader, bridge = await asyncio.open_unix_connection(path)
            await bridge_connection(reader, bridge)
        except (OSError, EOFError):
            # Expected during startup, reconnect or host-side shutdown.
            await asyncio.sleep(.2)
        finally:
            if bridge:
                await close(bridge)


async def spawn_owned(*argv, **kwargs):
    # If the owner is cancelled midway through spawn, still reap the child.
    start = asyncio.create_task(asyncio.create_subprocess_exec(*argv, **kwargs))
    try:
        return await asyncio.shield(start)
    except asyncio.CancelledError:
        proc = await start
        await stop_process(proc)
        raise


def run_owned(coro):
    """Normal SIGINT/TERM/HUP unwind through listener and child cleanup."""
    async def run():
        task = asyncio.current_task()
        loop = asyncio.get_running_loop()
        received = None

        def stop(signum):
            nonlocal received
            if received is None:
                received = signum
                task.cancel()

        signals = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
        for sig in signals:
            loop.add_signal_handler(sig, stop, sig)
        try:
            return await coro
        except asyncio.CancelledError:
            if received is not None:
                return 128 + received
            raise
        finally:
            for sig in signals:
                loop.remove_signal_handler(sig)

    return asyncio.run(run())


async def close_listeners(servers, shutdown):
    # Python 3.12+ wait_closed may also wait for accepted connections.
    # Close listening sockets first, then cancel/close active relay streams.
    for server in servers:
        server.close()
    await shutdown()
    for server in servers:
        # A stuck listener/connection is a failed shutdown, not a success.
        await asyncio.wait_for(server.wait_closed(), 10)


async def stop_process(proc):
    if proc.returncode is not None:
        return
    with contextlib.suppress(ProcessLookupError):
        proc.terminate()
    try:
        await asyncio.wait_for(proc.wait(), 10)
    except asyncio.TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        await proc.wait()


async def serve_inside(agent, path):
    # Foreground server belongs to this exact sandbox. Do not start a shared service.
    proc = await spawn_owned(agent, "serve", "--hostname", "127.0.0.1",
                                                "--port", str(INNER_PORT),
                                                stdout=asyncio.subprocess.DEVNULL,
                                                stdin=asyncio.subprocess.DEVNULL)
    workers = [asyncio.create_task(bridge_worker(path)) for _ in range(MAX_CONNECTIONS)]
    try:
        return await proc.wait()
    finally:
        for worker in workers:
            worker.cancel()
        await asyncio.gather(*workers, return_exceptions=True)
        await stop_process(proc)


def pairing_payload(url, code):
    if not isinstance(code, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,512}", code):
        raise ValueError("Invalid native OpenCode pairing code")
    return json.dumps({"code": code, "urls": [url]}, separators=(",", ":"))


def show_pair(url, code):
    import qrcode
    qr = qrcode.QRCode(border=4)
    qr.add_data(pairing_payload(url, code))
    print("Scan with the OpenCode app (one-time, expires after five minutes):", flush=True)
    qr.print_ascii(tty=os.isatty(1))
    print(f"{url}/auth/connect/{code}", flush=True)


def private_folder():
    path = state_dir() / "opencode-lan"
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    st = path.lstat()
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
        raise ValueError(f"{path} must be a private owner-only directory (0700)")
    return path


def write_session(path, data):
    # Publish a complete owner-only record atomically, without overwriting an
    # existing session. The session lock prevents competing publishers.
    fd, temporary = tempfile.mkstemp(prefix=".session-", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as file:
            json.dump(data, file)
        os.link(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def read_session(path):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)) as file:
        st = os.fstat(file.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
            raise ValueError("LAN pairing state must be a private owner-only file")
        return json.load(file)


def active_session():
    folder = private_folder()
    # Do not use a stale credential record left behind by a killed process.
    try:
        with FileLock(str(folder / "session.lock"), timeout=0):
            raise ValueError("No active LAN session; start harness agent/work --lan")
    except Timeout:
        pass
    try:
        session = read_session(folder / "session.json")
    except FileNotFoundError:
        raise ValueError("LAN session is starting or stopping; wait until it is ready") from None
    if session.get("version") != 1:
        raise ValueError("Restart the LAN session with this Harness version")
    return session


def private_client(session):
    return httpx.Client(transport=httpx.HTTPTransport(uds=session["private"]),
                        base_url="http://localhost", trust_env=False, timeout=15,
                        auth=("opencode", session["password"]))


def mint_code(client, url):
    response = client.post("/api/pair")
    if not response.is_success:
        raise RuntimeError(f"OpenCode could not create a pairing code (HTTP {response.status_code})")
    code = response.json().get("code")
    pairing_payload(url, code)
    return code


def pair():
    session = active_session()
    # Code must be minted by this exact foreground OpenCode server, via
    # a private host Unix listener. Never call 'opencode pair' (shared service).
    with private_client(session) as client:
        code = mint_code(client, session["url"])
    show_pair(session["url"], code)


def frontend_checks(private, public, url):
    """End-to-end native app protocol through the published LAN socket.

    The admin password is only sent over the private Unix relay. A disposable
    native pairing code and token are never printed or written to disk.
    """
    for method, path in (("GET", "/api/session"), ("POST", "/api/pair")):
        denied = public.request(method, path)
        if denied.status_code not in (401, 403):
            raise RuntimeError(f"LAN {path} accepted an unpaired request (HTTP {denied.status_code})")
    code = mint_code(private, url)
    headers = {"Accept": "application/json"}
    try:
        response = public.get(f"/auth/connect/{code}", headers=headers)
        if not response.is_success:
            raise RuntimeError(f"Native pairing redemption failed (HTTP {response.status_code})")
        token = response.json().get("token")
        if not isinstance(token, str) or not token or len(token) > 16384:
            raise RuntimeError("OpenCode did not return a native pairing token")
        public.cookies.clear()
        if not public.get("/api/session", auth=("opencode", token)).is_success:
            raise RuntimeError("Native pairing token was rejected by the LAN session API")
        public.cookies.clear()
        replay = public.get(f"/auth/connect/{code}", headers=headers)
        if replay.status_code not in (401, 403):
            raise RuntimeError(f"One-time pairing code replay was not rejected (HTTP {replay.status_code})")
    except httpx.HTTPError:
        # Never include the one-time pairing URL in an exception message.
        raise RuntimeError("LAN native pairing probe failed") from None
    return {"unauthenticated": "rejected", "pairing": "redeemed",
            "session_api": "authenticated", "replay": "rejected"}


def lan_check(ca_file=None):
    session = active_session()
    verify = ssl.create_default_context(cafile=str(Path(ca_file).expanduser())) if ca_file else True
    with private_client(session) as private, httpx.Client(
        base_url=session["url"], timeout=15, trust_env=False, verify=verify,
        follow_redirects=False,
    ) as public:
        result = frontend_checks(private, public, session["url"])
    print(json.dumps({"url": session["url"], **result}, indent=2))


async def verify_server(client, proc, password):
    """Prove the actual sandboxed server is responding and requires authentication."""
    async with asyncio.timeout(90):
        while proc.returncode is None:
            try:
                response = await client.get("/api/info", auth=("opencode", password), timeout=3)
                if response.is_success:
                    break
                if response.status_code in (401, 403):
                    raise RuntimeError("Sandboxed OpenCode rejected the generated server password")
            except httpx.TransportError:
                pass
            await asyncio.sleep(.25)
        else:
            raise RuntimeError("Sandboxed OpenCode exited before readiness")
        # Fail before exposing the LAN if unauthenticated callers can mint a token.
        for method, path in (("GET", "/api/session"), ("POST", "/api/pair")):
            denied = await client.request(method, path, timeout=10)
            if denied.status_code not in (401, 403):
                raise RuntimeError(f"OpenCode {path} did not reject unauthenticated access")
        session_response = await client.get("/api/session", auth=("opencode", password), timeout=10)
        if not session_response.is_success:
            raise RuntimeError("Sandboxed OpenCode session API is not available")
        response = await client.post("/api/pair", auth=("opencode", password), timeout=10)
        response.raise_for_status()
        code = response.json().get("code")
        pairing_payload("http://localhost", code)
        return code


def tls_context(config):
    if not config.tls_cert:
        return None
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(str(Path(config.tls_cert).expanduser()), str(Path(config.tls_key).expanduser()))
    return context


async def run_lan(config, command, cwd, env, *, context):
    """Own listeners and nono process together; no listener survives agent exit."""
    # Resolve a hostname once, require exactly one private address and pin the
    # same literal address for both bind() and the QR advertisement.
    bind_ip = config.resolve_bind()
    require_local_ipv4(bind_ip)
    folder = private_folder()
    lock = FileLock(str(folder / "session.lock"))
    try:
        lock.acquire(timeout=0)
    except Timeout:
        raise ValueError("An OpenCode LAN session is already running") from None
    manifest = folder / "session.json"
    try:
        manifest.unlink(missing_ok=True)
        password = secrets.token_urlsafe(32)
        tls = tls_context(config)
        network = ipaddress.IPv4Network(config.allow_from)
        with tempfile.TemporaryDirectory(prefix="mh-lan-", dir="/tmp") as tmp:
            bridge_path = str(Path(tmp) / "bridge.sock")
            private_path = str(Path(tmp) / "private.sock")
            host = HostRelay()
            servers = []
            proc = None
            try:
                bridge_server = await asyncio.start_unix_server(host.accept_bridge, bridge_path)
                servers.append(bridge_server)
                os.chmod(bridge_path, 0o600)
                private_server = await asyncio.start_unix_server(host.accept_client, private_path)
                servers.append(private_server)
                os.chmod(private_path, 0o600)
                child_env = dict(env, OPENCODE_PASSWORD=password)
                proc = await spawn_owned(*command(bridge_path), cwd=cwd, env=child_env)
                async with httpx.AsyncClient(transport=httpx.AsyncHTTPTransport(uds=private_path),
                                             base_url="http://localhost", trust_env=False) as http:
                    code = await verify_server(http, proc, password)

                async def from_lan(reader, writer):
                    peer = writer.get_extra_info("peername")
                    if not peer or ipaddress.ip_address(peer[0]) not in network:
                        await close(writer)
                        return
                    await host.accept_client(reader, writer)

                listener = await asyncio.start_server(from_lan, bind_ip, config.port, ssl=tls,
                                                      **({"ssl_handshake_timeout": 5} if tls else {}))
                servers.append(listener)
                url = config.url_for(bind_ip, listener.sockets[0].getsockname()[1])
                write_session(manifest, {"version": 1, "private": private_path, "password": password,
                                         "url": url, "context": context})
                if not tls:
                    print("WARNING: OpenCode LAN uses cleartext HTTP; use only on a trusted private network.", flush=True)
                print(f"OpenCode LAN listening at {url}; Ctrl+C stops the sandbox and listener.", flush=True)
                show_pair(url, code)
                print("From another terminal: harness attach | harness pair | harness lan-check", flush=True)
                return await proc.wait()
            finally:
                manifest.unlink(missing_ok=True)
                try:
                    await close_listeners(servers, host.shutdown)
                finally:
                    if proc is not None:
                        await stop_process(proc)
    finally:
        lock.release()
