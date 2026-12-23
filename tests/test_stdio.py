"""Real legacy MCP stdio handshake with a synthetic HTTP server (not a nono test)."""
import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import subprocess
import sys
import threading
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from modern_harness.worker_mcp import TOOLS


def test_stdio_roundtrip(tmp_path):
    root = tmp_path / "checkout"
    root.mkdir()
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    observed = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            observed.append((self.path, self.headers["Authorization"]))
            body = json.dumps({"sources": 0, "fragments": 0, "notes": 0}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=http.serve_forever, daemon=True)
    thread.start()
    env = {k:v for k,v in os.environ.items() if not k.lower().endswith("_proxy")}
    env.update(HARNESS_API_KEY="test-key", HARNESS_URL=f"http://127.0.0.1:{http.server_port}",
               HARNESS_CACHE_DIR=str(tmp_path / "cache"), NO_PROXY="localhost,127.0.0.1")

    async def verify():
        # CI installs the package, local development may use a user-site editable install.
        params = StdioServerParameters(command=sys.executable, args=(["-I"] if sys.prefix != sys.base_prefix else []) + ["-m", "modern_harness.cli", "mcp"],
                                      cwd=str(root), env=env)
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                assert {tool.name for tool in (await session.list_tools()).tools} == TOOLS
                result = await session.call_tool("statistics", {})
                assert not result.isError

    try:
        asyncio.run(asyncio.wait_for(verify(), timeout=20))
        assert len(observed) == 1
        assert observed[0][0].startswith("/knowledge/statistics?repository_id=")
        assert observed[0][1] == "Bearer test-key"
    finally:
        http.shutdown()
        http.server_close()
        thread.join(timeout=3)
