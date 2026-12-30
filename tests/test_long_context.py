"""Contract tests: large request handling is not native model qualification."""
import asyncio
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
import yaml
from fastapi.testclient import TestClient
from tokenizers import Tokenizer
from tokenizers.models import WordLevel
from tokenizers.pre_tokenizers import Whitespace

from modern_harness.context_limits import MAX_CONTEXT_TOKENS
from modern_harness.deployment_model import Topology, load_topology
from modern_harness.deployment_render import render
from modern_harness.gateway_context import Scope, FIXED_NOTICE
from modern_harness.inference_diagnostics import inspect_capacity, context_probe
from modern_harness.intelligence_gateway import create_app, SESSION_PATH
from modern_harness.tokenizer_budget import OfflineTokenizer
from modern_harness.worker_agent import merged_config

ROOT = Path(__file__).parents[1]
KEY = "test-ordinary-not-production"
ADMIN = "test-administrator-not-production"


@pytest.fixture
def artifact(tmp_path):
    path = tmp_path / "tokenizer.json"
    tok = Tokenizer(WordLevel(vocab={"[UNK]":0, "x":1, "giraffe":2, "anatomy":3}, unk_token="[UNK]"))
    tok.pre_tokenizer = Whitespace()
    # Deliberately configured truncation/padding must be turned off.
    tok.enable_truncation(max_length=5)
    tok.enable_padding(length=8)
    tok.save(str(path))
    return {"path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def auth(key):
    return {"Authorization": "Bearer " + key}


def test_deployment_long_context_contract(tmp_path, artifact, deployment_network):
    data = load_topology(ROOT/"deployments/harness.single.example.toml")[0].model_dump(mode="json")
    data["agent"].update(context=1_000_000, output=32768)
    with pytest.raises(ValueError, match="inference.context_limit"):
        Topology.model_validate(data)
    data["inference"].update(context_limit=MAX_CONTEXT_TOKENS, request_timeout_seconds=1800)
    data["gateway"].update(request_limit_bytes=16*1024*1024, tokenizers={"coding":artifact})
    topo = Topology.model_validate(data)
    cfg = topo.worker_config("local", resolve_tools=False)
    assert cfg.inference.context_limit == MAX_CONTEXT_TOKENS
    provider = merged_config({}, cfg)["providers"]["harness"]
    assert provider["models"]["coding"]["limit"] == {"context":1_000_000, "output":32768}
    assert provider["settings"]["headerTimeout"] == (1800+5+30)*1000
    compose = render(topo,"local",tmp_path/"compose",ROOT)[0].compose
    env = compose["services"]["intelligence_gateway"]["environment"]
    assert env["HARNESS_CONTEXT_LIMIT"] == str(MAX_CONTEXT_TOKENS)
    assert env["HARNESS_REQUEST_LIMIT_BYTES"] == str(16*1024*1024)
    assert env["HARNESS_INFERENCE_TIMEOUT_SECONDS"] == "1800"
    assert json.loads(env["HARNESS_CONTEXT_TOKENIZERS"])["coding"]["sha256"] == artifact["sha256"]
    assert any(v["target"]=="/app/context-tokenizers/coding.json" and v["read_only"]
               for v in compose["services"]["intelligence_gateway"]["volumes"])
    router = yaml.safe_load((tmp_path/"compose/litellm.yaml").read_text())["router_settings"]
    assert router == {"timeout":1800,"num_retries":0}
    data["agent"]["context"] = MAX_CONTEXT_TOKENS+1
    with pytest.raises(ValueError):
        Topology.model_validate(data)


def test_pinned_tokenizer_does_not_truncate(artifact):
    count = OfflineTokenizer(**artifact)
    assert count("x "*2000) == 2000
    assert count("x") == 1
    with pytest.raises(ValueError, match="SHA-256"):
        OfflineTokenizer(artifact["path"], "0"*64)


def test_gateway_large_request_and_abstention(artifact):
    rid = str(uuid4())
    received, queries = [], []
    class Wire(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'{"choices":[{"message":{"content":"ok"},"finish_reason":"stop"}]}'
    async def model(req):
        received.append(json.loads(req.content))
        return httpx.Response(200,headers={"content-type":"application/json"},stream=Wire())
    async def knowledge(req):
        queries.append(json.loads(req.content))
        return httpx.Response(200,json={"groups":[{"repository_id":rid,"results":[{
            "repository_id":rid,"relative_path":"reference.txt","line":1,"offset":0,
            "digest":"a"*64,"text":"giraffe anatomy"}]}]})
    config = {"repositories":[rid],"model":"coding","context":1_000_000,"output":32768}
    with TestClient(create_app(key=KEY,admin_key=ADMIN,models="coding")) as client:
        assert client.post(SESSION_PATH,headers=auth(ADMIN),json=config).json()["error"]["code"]=="context_limit"
    app = create_app(key=KEY,admin_key=ADMIN,models="coding",context_limit=MAX_CONTEXT_TOKENS,
                     tokenizer_specs={"coding":artifact},request_limit=16*1024*1024,
                     upstream_transport=httpx.MockTransport(model),knowledge_transport=httpx.MockTransport(knowledge))
    with TestClient(app) as client:
        reg=client.post(SESSION_PATH,headers=auth(ADMIN),json=config)
        assert reg.status_code==200, reg.text
        info=reg.json()
        assert info["context_limit"]==1_000_000 and info["output_limit"]==32768
        assert info["context_budget_method"]=="tokenizer_json"
        token=info["api_key"]
        # Over 262k tokens, with a large preceding history and last user query.
        prefix="x "*700_000
        body={"model":"coding","messages":[{"role":"system","content":prefix},
                    {"role":"user","content":"giraffe anatomy"}],"max_tokens":32768}
        r=client.post("/v1/chat/completions",headers=auth(token),json=body)
        assert r.status_code==200 and r.headers["x-harness-context"]=="enriched"
        assert received[-1]["messages"][0]["content"]==prefix
        assert FIXED_NOTICE in received[-1]["messages"][1]["content"]
        meta=client.get(SESSION_PATH+"/context",headers=auth(token)).json()["budget"]
        assert meta["serialized_input_count"]>=700_000 and meta["method"]=="tokenizer_json"
        assert meta["remaining"]>0 and not meta["native_token_count_verified"]
        assert len(queries)==1
        # The gateway does NOT drop history, reduce output or call retrieval
        # when the advisory budget is insufficient; backend owns acceptance.
        body["messages"][0]["content"]="x "*960_000
        r=client.post("/v1/chat/completions",headers=auth(token),json=body)
        assert r.status_code==200 and r.headers["x-harness-context"]=="budget"
        assert received[-1]==body and len(queries)==1


def test_transport_limit_is_separate():
    received=[]
    class Wire(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"ok"
    async def model(req):
        received.append(len(req.content))
        return httpx.Response(200,stream=Wire())
    body={"model":"coding","messages":[{"role":"user","content":"x"*(9*1024*1024)}]}
    with TestClient(create_app(key=KEY,models="coding",request_limit=16*1024*1024,
                  upstream_transport=httpx.MockTransport(model))) as client:
        assert client.post("/v1/chat/completions",headers=auth(KEY),json=body).status_code==200
    assert received[0]>8*1024*1024
    with TestClient(create_app(key=KEY,models="coding",upstream_transport=httpx.MockTransport(model))) as client:
        assert client.post("/v1/chat/completions",headers=auth(KEY),json=body).status_code==413
    assert len(received)==1


def test_capacity_metadata_and_token_probe(artifact):
    async def model(req):
        assert req.url.path=="/v1/models"
        return httpx.Response(200,json={"data":[{"id":"other","context_length":4096},
                {"id":"strata","context_length":1_048_576,"max_model_len":1_000_000}]})
    report=asyncio.run(inspect_capacity("http://example.test","strata","",
                                      transport=httpx.MockTransport(model)))
    assert report["reported_context_limit"]==1_000_000
    assert report["metadata_conflict"] and not report["native_context_verified"]
    tokenizer=OfflineTokenizer(**artifact)
    text, marks, count=context_probe(input_tokens=8192,tokenizer=tokenizer)
    assert 8176<=count<=8192 and tokenizer(text)==count
    assert all(mark in text for mark in marks)
    assert Scope(repositories=[uuid4()],model="coding",context=MAX_CONTEXT_TOKENS,output=8192).context==MAX_CONTEXT_TOKENS


def test_capacity_runs_on_split_inference_owner(monkeypatch, capsys, deployment_network):
    from modern_harness import inference_diagnostics as diag
    data=load_topology(ROOT/"deployments/harness.example.toml")[0].model_dump(mode="json")
    data["placement"]["agent"]["host"]="storage"
    topo=Topology.model_validate(data)
    monkeypatch.setattr(diag,"load_topology",lambda *_:(topo,None))
    monkeypatch.setattr(diag,"local_host",lambda *_:"compute")
    monkeypatch.setattr(diag,"load_key",lambda *a,**k:None)
    monkeypatch.setattr(diag,"executable",lambda *_: (_ for _ in ()).throw(ValueError("not installed")))
    async def metadata(*a,**k):
        return {"reported_context_limit":65536}
    monkeypatch.setattr(diag,"inspect_capacity",metadata)
    assert diag.diagnostics(SimpleNamespace(config=None,action="capacity",out=None))==0
    assert json.loads(capsys.readouterr().out)["configured_agent_vs_reported"]=="within_reported"


def test_usage_observer_fragmented_and_oversize():
    from modern_harness.usage_observer import UsageObserver, LIMIT
    sse = UsageObserver("text/event-stream")
    sse.feed(b'data: {"choices":[{"delta":{"content":"' + b"x"*(LIMIT+1))
    sse.feed(b'"}}]}\n\ndata: {"usage": {"prompt_')
    sse.feed(b'tokens":901234,"completion_tokens":12,"total_tokens":901246}}\n\ndata: [DONE]\n\n')
    assert sse.finish()=={"prompt_tokens":901234,"completion_tokens":12,"total_tokens":901246}
    plain=UsageObserver("application/json")
    plain.feed(b'{"usage":{"prompt_tokens":100,')
    plain.feed(b'"completion_tokens":2}}')
    assert plain.finish()=={"prompt_tokens":100,"completion_tokens":2}


def test_long_session_requires_gateway_ack(monkeypatch, tmp_path):
    from modern_harness.gateway_session import model_session
    from modern_harness.worker_config import WorkerConfig
    from modern_harness.workspaces import Selection, Checkout
    monkeypatch.setenv("HARNESS_API_KEY",KEY)
    monkeypatch.setenv("HARNESS_GATEWAY_ADMIN_KEY",ADMIN)
    cfg=WorkerConfig.model_validate({
        "server":{"gateway":"http://example.test/v1","knowledge":"http://example.test:8001","intelligence":True},
        "inference":{"context_limit":MAX_CONTEXT_TOKENS},"agent":{"context":1_000_000,"output":8192}})
    root=tmp_path/"project"
    root.mkdir()
    selection=Selection("project",(Checkout("project",root,"write"),))
    token="mh-session-"+"x"*43
    methods=[]
    def handler(req):
        methods.append(req.method)
        if req.method=="POST":
            scope=json.loads(req.content)
            assert scope["context"]==1_000_000 and scope["estimated_context"]
            return httpx.Response(200,json={"api_key":token,"context_limit":262144,"output_limit":8192})
        assert req.headers["authorization"]=="Bearer "+token
        return httpx.Response(204)
    with pytest.raises(RuntimeError,match="context limits"):
        with model_session(cfg,selection,tmp_path/"cache",transport=httpx.MockTransport(handler)):
            pytest.fail("A mismatched gateway scope must never start the agent")
    assert methods==["POST","DELETE"]
