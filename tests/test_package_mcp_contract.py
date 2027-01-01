"""Exercise the package capability over the real MCP protocol, without downloads."""
import asyncio

from mcp.shared.memory import create_connected_server_and_client_session

from modern_harness.qualification import PACKAGE_PROBES, probe_packages
from modern_harness.worker_mcp import WorkerKnowledge, build_mcp


def test_package_receipts_reach_qualification_as_structured_content(tmp_path):
    worker = WorkerKnowledge(tmp_path, "http://fixture.example:8001", "fixture-key")
    calls = []

    def fetch(source, name, version, filename):
        calls.append(source)
        return {
            "source": source, "name": name, "version": version,
            "filename": filename or f"{name}-{version}.tgz",
            "sha256": "a" * 64, "size": 12,
            "path": str(tmp_path / "fixture"),
        }

    async def check():
        server = build_mcp(worker, packages=fetch)
        # MCP 1.12 expects the underlying protocol server, not FastMCP.
        async with create_connected_server_and_client_session(server._mcp_server) as session:
            tools = (await session.list_tools()).tools
            package_tool = next(tool for tool in tools if tool.name == "fetch_public_package")
            assert package_tool.outputSchema is not None
            assert package_tool.outputSchema["type"] == "object"
            rows = await probe_packages(session, ["npm", "pypi"])
            assert rows == [
                {"source": source, "status": "passed", "sha256": "a" * 64, "size": 12}
                for source in ("npm", "pypi")
            ]

    asyncio.run(check())
    assert calls == ["npm", "pypi"]


def test_package_error_is_structured_but_not_qualified(tmp_path):
    worker = WorkerKnowledge(tmp_path, "http://fixture.example:8001", "fixture-key")
    error = {"error": "Select an exact non-yanked wheel filename", "wheels": ["fixture-1.0-py3-none-any.whl"]}

    async def check():
        server = build_mcp(worker, packages=lambda *args: error)
        async with create_connected_server_and_client_session(server._mcp_server) as session:
            result = await session.call_tool("fetch_public_package", PACKAGE_PROBES["pypi"])
            assert result.structuredContent == error
            assert await probe_packages(session, ["pypi"]) == [
                {"source": "pypi", "status": "failed", "reason": "no_verified_artifact"}
            ]

    asyncio.run(check())
