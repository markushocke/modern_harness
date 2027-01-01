import asyncio
import base64
import io
import json
import random
from types import SimpleNamespace
from uuid import uuid4

import httpx
from PIL import Image
import pytest

from modern_harness.vision_probe import challenge,probe,PROMPT
from modern_harness.qualification import probe_packages,summarize,probe_executables


def test_random_image_probe_verifies_grounding_only():
    rng=random.Random(23)
    samples=[challenge(rng),challenge(rng)]
    assert samples[0][1]!=samples[1][1]
    calls=[]
    def handler(request):
        body=json.loads(request.content)
        assert request.url.path=="/v1/chat/completions"
        assert body["model"]=="vision" and request.headers["authorization"]=="Bearer fixture"
        text,image=body["messages"][0]["content"]
        assert text["text"]==PROMPT
        png=image["image_url"]["url"].split(",",1)[1]
        assert Image.open(io.BytesIO(base64.b64decode(png))).size==(640,384)
        expected_png,answer=samples[len(calls)]
        assert png==expected_png
        calls.append(png)
        # Protocol fixture, not evidence of a real model seeing the screenshot.
        return httpx.Response(200,json={"choices":[{"finish_reason":"stop","message":{"content":json.dumps(answer)}}]})
    result=asyncio.run(probe("http://gateway.example.internal/v1","fixture","vision",
                rng=random.Random(23),transport=httpx.MockTransport(handler)))
    assert result["image_grounding_verified"] and not result["domain_quality_verified"]
    assert len(set(calls))==2 and "base64" not in json.dumps(result)


@pytest.mark.parametrize("kind",["ignored","truncated","unauthorized"])
def test_failed_image_grounding(kind):
    _,answer=challenge(random.Random(23))
    def handler(_):
        if kind=="unauthorized":
            return httpx.Response(403,json={})
        return httpx.Response(200,json={"choices":[{"finish_reason":"length" if kind=="truncated" else "stop",
            "message":{"content":json.dumps(answer)}}]})
    result=asyncio.run(probe("http://gateway.example.internal/v1","fixture","vision",
        rng=random.Random(23),transport=httpx.MockTransport(handler)))
    assert not result["image_grounding_verified"]
    assert not result["domain_quality_verified"]


def test_package_probe_public_pinned_downloads_only():
    calls=[]
    class MCP:
        async def call_tool(self,name,args):
            assert name=="fetch_public_package"
            calls.append(args)
            return SimpleNamespace(isError=False,structuredContent={**args,"sha256":"c"*64,"size":12,"path":"/private/path"})
    rows=asyncio.run(probe_packages(MCP(),["pypi","npm"]))
    assert all(r["status"]=="passed" for r in rows) and len(calls)==2
    assert all(c["version"]!="latest" for c in calls)
    assert "/private/path" not in json.dumps(rows)
    with pytest.raises(ValueError):
        asyncio.run(probe_packages(MCP(),["other"]))


def test_executable_probe_uses_exact_approved_aliases(tmp_path):
    tool=tmp_path/"node"
    tool.write_text("#!/bin/sh\nexit 0\n")
    tool.chmod(0o700)
    assert all(row["status"]=="passed" for row in probe_executables(str(tool),["node"],tmp_path))
    assert probe_executables(str(tool),["npm"],tmp_path)[-1]["status"]=="failed"


def test_qualification_requires_correlated_measurements_and_nono_audit():
    session=uuid4()
    trace,span=str(uuid4()),str(uuid4())
    rows=[]
    def event(producer,stage,component="knowledge",**extra):
        rows.append({"producer":producer,"stage":stage,"component":component,"outcome":"completed",
                     "trace_id":trace,"span_id":None,"parent_span_id":None,**extra})
    event("worker","sandbox_lifetime","nono")
    event("sandbox_mcp","list_repositories")
    event("sandbox_mcp","statistics",span_id=span)
    event("knowledge","GET_statistics",parent_span_id=span)
    event("nono_audit_observed","session_end","nono")
    store=SimpleNamespace(snapshot=lambda **kw:(rows,0))
    assert summarize(store,session,0,())["status"]=="passed"
    assert summarize(store,session,0,("npm",))["status"]=="incomplete"
    rows[-2]["parent_span_id"]=str(uuid4())
    assert summarize(store,session,0,())["status"]=="incomplete"
