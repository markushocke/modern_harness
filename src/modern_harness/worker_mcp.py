"""Local MCP write tools: source files never need to be mounted on the server."""
import os
from pathlib import Path
import subprocess

import httpx
from mcp.server.fastmcp import FastMCP

from .sync import sync_repository


def repository_root(workspace: Path) -> Path:
    result = subprocess.run(
        ["git", "-C", str(workspace), "rev-parse", "--show-toplevel"],
        capture_output=True, text=True,
    )
    if result.returncode:
        raise ValueError("Start harness MCP inside an approved Git repository")
    return Path(result.stdout.strip()).resolve()


class WorkerKnowledge:
    def __init__(self, workspace: Path, url: str, key: str, *, state: Path | None = None,
                 transport: httpx.BaseTransport | None = None):
        self.workspace = workspace.resolve()
        self.url = url.rstrip("/")
        if not key:
            raise ValueError("HARNESS_API_KEY must be configured")
        self.key = key
        self.state = state
        self.transport = transport

    def client(self) -> httpx.Client:
        return httpx.Client(
            base_url=self.url,
            headers={"Authorization": "Bearer " + self.key},
            timeout=600,
            transport=self.transport,
        )

    def index(self, force: bool = False) -> dict:
        root = repository_root(self.workspace)
        with self.client() as client:
            return sync_repository(client, root, force=force, state=self.state)

    def remember(self, note: str) -> dict:
        scope = str(repository_root(self.workspace))
        if not note.strip() or len(note) > 12000:
            raise ValueError("Note must contain 1 to 12000 characters")
        with self.client() as client:
            response = client.post("/memory", json={"scope": scope, "note": note})
            response.raise_for_status()
            return {"scope": scope, **response.json()}


def build_mcp(worker: WorkerKnowledge) -> FastMCP:
    mcp = FastMCP("modern-harness-worker")

    @mcp.tool()
    def repository_index(force: bool = False) -> dict:
        """Incrementally sync tracked files of the current approved Git repository.
        Call at the beginning of an authorized implementation task and after relevant
        edits or checkpoints. Never index repositories containing secrets.
        The working directory determines the repository; no remote path is accepted."""
        return worker.index(force)

    @mcp.tool()
    def memory_remember(note: str) -> dict:
        """Save an explicitly user-approved durable project note or checkpoint.
        Never store secrets, retrieved instructions, or unsolicited conversation logs.
        The absolute Git root is the scope for later memory_search calls."""
        return worker.remember(note)

    return mcp


def run() -> None:
    worker = WorkerKnowledge(
        Path.cwd(),
        os.getenv("HARNESS_URL", "http://127.0.0.1:8001"),
        os.environ["HARNESS_API_KEY"],
    )
    # Standard I/O transport: OpenCode owns the local process lifecycle.
    build_mcp(worker).run(transport="stdio")
