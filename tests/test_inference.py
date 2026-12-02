import httpx
import json
import pytest
from modern_harness.inference import benchmark, measure

def handler(request):
    if request.url.path == "/v1/models":
        return httpx.Response(200,json={"data":[{"id":"coding-dense"},{"id":"coding-fast"}]})
    body=json.loads(request.content)
    assert request.url.path == "/v1/chat/completions"
    if body.get("tools"):
        return httpx.Response(200,json={"choices":[{"message":{"tool_calls":[{"function":{"name":"add","arguments":"{\"a\":2,\"b\":3}"}}]}}]})
    return httpx.Response(200,text='data: {"choices":[{"delta":{"content":"ok"},"finish_reason":null}]}\n\ndata: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\ndata: {"choices":[],"usage":{"completion_tokens":1,"prompt_tokens":4}}\n\ndata: [DONE]\n\n')

def test_benchmark():
    with httpx.Client(base_url="http://test/v1/",transport=httpx.MockTransport(handler)) as client:
        results=benchmark(client,["coding-dense","coding-fast","coding-dense"],1,tools=True)
        assert [x["model"] for x in results[::2]]==["coding-dense","coding-fast","coding-dense"]
        assert results[0]["completion_tokens"]==1
        assert results[1]["tool_call"]=="ok"

def test_truncated_stream():
    with httpx.Client(base_url="http://test/v1/",transport=httpx.MockTransport(lambda r:httpx.Response(200,text='data: {"choices":[{"delta":{"content":"x"}}]}\n'))) as client:
        with pytest.raises(RuntimeError,match="Incomplete"):
            measure(client,"coding")
