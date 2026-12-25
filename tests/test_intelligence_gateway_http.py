"""Loopback HTTP integration with real TCP, uvicorn and httpx.

The knowledge/model providers are deterministic fixtures, not Strata/Qdrant.
"""
from contextlib import contextmanager, ExitStack
import socket
import threading
import asyncio
from uuid import uuid4

import httpx
import pytest
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import StreamingResponse
from modern_harness.intelligence_gateway import create_app, SESSION_PATH

KEY = "ordinary-integration-test-key"
ADMIN = "admin-integration-test-key"


@contextmanager
def serve(app):
    ready = threading.Event()
    class Server(uvicorn.Server):
        async def startup(self, sockets=None):
            await super().startup(sockets=sockets)
            ready.set()
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        try:
            listener.bind(("127.0.0.1", 0))
        except PermissionError:
            pytest.skip("Executor denies TCP loopback bind")
        port = listener.getsockname()[1]
        server = Server(uvicorn.Config(app, log_level="error", access_log=False,
                                       timeout_graceful_shutdown=3, ws="none"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            assert ready.wait(5) and server.started, "Loopback server failed to start"
            yield f"http://127.0.0.1:{port}"
        finally:
            server.should_exit = True
            thread.join(6)
            assert not thread.is_alive(), "Loopback server did not shut down"


def test_real_http_gateway_streams_and_propagates_disconnect():
    rid = str(uuid4())
    knowledge = FastAPI()
    model = FastAPI()
    seen = []
    first = threading.Event()
    disconnected = threading.Event()

    @knowledge.post("/knowledge/context-search")
    async def search(request: Request):
        assert request.headers["authorization"] == "Bearer " + KEY
        body = await request.json()
        assert body["repository_ids"] == [rid]
        return {"groups": [{"repository_id": rid, "results": [
            {"repository_id": rid, "relative_path": "contract.cpp", "line": 2,
             "offset": 0, "digest": "a" * 64, "text": "Cancellation contract"}]}]}

    @model.post("/v1/chat/completions")
    async def complete(request: Request):
        assert request.headers["authorization"] == "Bearer " + KEY
        seen.append(await request.json())

        async def events():
            try:
                yield b'data: {"choices":[{"delta":{"content":"first"}}]}\n\n'
                first.set()
                await asyncio.Event().wait()  # only client disconnect or shutdown can complete this
            finally:
                disconnected.set()
        return StreamingResponse(events(), media_type="text/event-stream")

    with ExitStack() as stack:
        knowledge_url = stack.enter_context(serve(knowledge))
        model_url = stack.enter_context(serve(model))
        gateway = create_app(key=KEY, admin_key=ADMIN, upstream=model_url, knowledge=knowledge_url)
        gateway_url = stack.enter_context(serve(gateway))
        with httpx.Client(base_url=gateway_url, timeout=5, trust_env=False) as http:
            response = http.post(SESSION_PATH, headers={"Authorization": "Bearer " + ADMIN}, json={
                "repositories": [rid], "model": "coding", "context": 65536, "output": 8192})
            response.raise_for_status()
            token = response.json()["api_key"]
            with http.stream("POST", "/v1/chat/completions", headers={"Authorization": "Bearer " + token},
                             json={"model": "coding", "messages": [{"role": "user", "content": "Cancellation"}],
                                   "stream": True}) as response:
                response.raise_for_status()
                assert response.headers["x-harness-context"] == "enriched"
                assert response.headers["x-harness-context-items"] == "1"
                assert next(response.iter_lines()) == 'data: {"choices":[{"delta":{"content":"first"}}]}'
                assert first.wait(2)
                assert not disconnected.is_set()
            assert disconnected.wait(3), "Closing client stream did not cancel backend streaming"
            assert len(seen) == 1
            assert "contract.cpp" in seen[0]["messages"][0]["content"]
            assert http.delete(SESSION_PATH, headers={"Authorization": "Bearer " + token}).status_code == 204
