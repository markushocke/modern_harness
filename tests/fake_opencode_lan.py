"""Synthetic native OpenCode API for the W7 real-socket/process regression.

Not a model, OpenCode binary, or nono test. The actual bridge worker is reused.
"""
import asyncio
import base64
import os
import secrets
import sys

from modern_harness import opencode_lan as lan

PASSWORD = "Basic " + base64.b64encode(("opencode:" + os.environ["OPENCODE_PASSWORD"]).encode()).decode()
TOKEN = "Basic " + base64.b64encode(b"opencode:synthetic-paired-token").decode()
codes = set()


async def handler(reader, writer):
    import json
    try:
        raw = (await reader.readuntil(b"\r\n\r\n")).decode()
        method, path, _ = raw.splitlines()[0].split()
        headers = dict(line.split(":", 1) for line in raw.splitlines()[1:] if ":" in line)
        auth = next((v.strip() for k, v in headers.items() if k.lower() == "authorization"), "")
        status = 200
        if path.startswith("/auth/connect/"):
            code = path.rsplit("/", 1)[-1]
            if code in codes:
                codes.remove(code)
                body = {"token": "synthetic-paired-token"}
            else:
                status, body = 401, {}
        elif auth not in (PASSWORD, TOKEN):
            status, body = 401, {}
        elif path == "/api/pair" and method == "POST" and auth == PASSWORD:
            code = secrets.token_urlsafe(16)
            codes.add(code)
            body = {"code": code}
        elif path == "/api/info":
            body = {"server": "synthetic"}
        elif path == "/api/session":
            body = [{"id": "same-session"}]
        elif path == "/stream":
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n\r\ndata: active\n\n")
            await writer.drain()
            await reader.read()
            return
        else:
            status, body = 404, {}
        contents = json.dumps(body).encode()
        writer.write(f"HTTP/1.1 {status} {'OK' if status == 200 else 'Error'}\r\n"
                     f"Content-Type: application/json\r\nContent-Length: {len(contents)}\r\nConnection: close\r\n\r\n".encode() + contents)
        await writer.drain()
    except (OSError, EOFError):
        pass
    finally:
        await lan.close(writer)


async def main():
    backend = await asyncio.start_server(handler, "127.0.0.1", 0)
    lan.INNER_PORT = backend.sockets[0].getsockname()[1]
    workers = [asyncio.create_task(lan.bridge_worker(sys.argv[1])) for _ in range(lan.MAX_CONNECTIONS)]
    try:
        await asyncio.Event().wait()
    finally:
        for task in workers:
            task.cancel()
        await asyncio.gather(*workers, return_exceptions=True)
        backend.close()
        await backend.wait_closed()


if __name__ == "__main__":
    raise SystemExit(lan.run_owned(main()))
