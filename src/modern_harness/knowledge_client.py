"""One authenticated REST client used by CLI and the local MCP adapter."""
import os
import httpx


def client(url=None, key=None, transport=None, *, trust_env=True):
    key = key or os.environ.get("HARNESS_API_KEY")
    if not key:
        raise ValueError("HARNESS_API_KEY must be configured")
    from .tool_telemetry import trace_headers
    return httpx.Client(base_url=(url or os.getenv("HARNESS_URL", "http://127.0.0.1:8001")).rstrip("/"),
                        headers={"Authorization": "Bearer " + key,
                                 **(trace_headers() if key.startswith("mh-project-") else {})}, timeout=600, transport=transport,
                        trust_env=trust_env)


def request(http, method, path, **kwargs):
    response = http.request(method, path, **kwargs)
    response.raise_for_status()
    return response.json()
