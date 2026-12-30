"""Operator-only bounded tests of the existing direct inference endpoint.

These are service diagnostics, not project benchmark sessions or a scheduler.
No model download, restart, profile rewrite or inference retry.
"""
import asyncio
import json
import os
import secrets
import time
from pathlib import Path
import subprocess

import httpx

from .worker_config import load_config
from .credentials import load_key
from .worker_services import executable


async def check_queue(url, model, key, *, concurrency=4, max_tokens=128, transport=None):
    if not 2 <= concurrency <= 8 or not 16 <= max_tokens <= 256:
        raise ValueError("Bounded concurrency 2..8 and 16..256 output tokens required")
    headers = {"Authorization": "Bearer " + key} if key else {}
    async with httpx.AsyncClient(base_url=url, headers=headers, trust_env=False,
                                 timeout=httpx.Timeout(120, connect=5), transport=transport,
                                 follow_redirects=False) as http:
        async def sample(number, origin):
            start = time.monotonic()
            result = {"request": number, "start_s": round(start-origin, 4), "complete": False}
            body = {"model": model, "stream": True, "max_tokens": max_tokens, "temperature": 0,
                    "messages": [{"role": "user", "content": f"Test {secrets.token_hex(4)}. List 150 distinct everyday objects, one per line."}]}
            first = None
            finished = done = False
            try:
                async with asyncio.timeout(150):
                    async with http.stream("POST", "/v1/chat/completions", json=body) as response:
                        result["http"] = response.status_code
                        result["headers_s"] = round(time.monotonic()-origin, 4)
                        response.raise_for_status()
                        async for line in response.aiter_lines():
                            if not line.startswith("data:"):
                                continue
                            data = line[5:].strip()
                            if data == "[DONE]":
                                done = True
                                break
                            event = json.loads(data)
                            if event.get("error"):
                                result["error"] = "sse_error"
                                break
                            usage = event.get("usage")
                            if isinstance(usage, dict):
                                result["usage"] = {k:v for k,v in usage.items() if k in ("prompt_tokens","completion_tokens","total_tokens") and type(v) is int and v >= 0}
                            for choice in event.get("choices", []):
                                delta = choice.get("delta") or {}
                                if first is None and (delta.get("content") or delta.get("reasoning_content")):
                                    first = time.monotonic()
                                    result["first_token_s"] = round(first-origin, 4)
                                    result["ttft_s"] = round(first-start, 4)
                                if choice.get("finish_reason") is not None:
                                    finished = True
                result["complete"] = bool(finished and done and first is not None and "error" not in result)
            except (TimeoutError, httpx.HTTPError, ValueError, TypeError, AttributeError) as exc:
                result["error"] = type(exc).__name__
            result["end_s"] = round(time.monotonic()-origin, 4)
            result["elapsed_s"] = round(time.monotonic()-start, 4)
            return result
        baseline = await sample("single", time.monotonic())
        if not baseline["complete"]:
            return {"baseline":baseline,"parallel":[],"recovery":None,"complete":False,
                    "queue_wait_verified":False,"batching_verified":False}
        origin = time.monotonic()
        parallel = await asyncio.gather(*(sample(i, origin) for i in range(1, concurrency+1)))
        recovery = await sample("recovery", time.monotonic())
        complete = all(x["complete"] for x in [*parallel,recovery])
        ordered = sorted((x for x in parallel if x["complete"]),key=lambda x:x["first_token_s"])
        overlaps = any(a["end_s"] > b["first_token_s"] for a,b in zip(ordered,ordered[1:]))
        return {"baseline":baseline,"parallel":parallel,"recovery":recovery,"complete":complete,
                "generation_window_overlap_observed":overlaps,
                "queue_wait_verified":False,"batching_verified":False,
                "note":"Client-observed timings only; compare native slot/queue telemetry before concluding FIFO, fairness or batching."}


async def check_context(url, model, key, *, input_bytes, transport=None):
    """Three fresh nonces distributed throughout a synthetic prompt.

    Bytes are an explicit workload size, not a token promise. Backend usage
    and exact nonce recall are necessary evidence, not proof of KV isolation.
    """
    if not 4096 <= input_bytes <= 6_000_000:
        raise ValueError("Choose 4096..6000000 input bytes explicitly")
    marks = [secrets.token_hex(8) for _ in range(3)]
    filler = "A quiet orchard contains rows of apple trees, a wooden fence, and a narrow gravel path. "
    segment = (filler * (input_bytes//(2*len(filler))+1))[:input_bytes//2]
    question = chr(10).join([f"START={marks[0]}", segment, f"MIDDLE={marks[1]}", segment,
                                f"END={marks[2]}",
                                "Return exactly the three marker values START, MIDDLE, END in that order."])
    data = {"model":model,"messages":[{"role":"user","content":question}],
            "stream":False,"temperature":0,"max_tokens":128}
    result = {"input_bytes":len(question.encode()),"prompt_tokens_reported":None,
              "recall_verified":False,"kv_isolation_verified":False}
    start=time.monotonic()
    try:
        async with httpx.AsyncClient(base_url=url, headers={"Authorization":"Bearer "+key} if key else {},
                                     follow_redirects=False, trust_env=False, transport=transport,
                                     timeout=httpx.Timeout(900,connect=5)) as http:
            async with asyncio.timeout(900):
                r=await http.post("/v1/chat/completions",json=data)
                result["http"]=r.status_code
                r.raise_for_status()
                payload=r.json()
                usage=payload.get("usage") or {}
                tokens=usage.get("prompt_tokens")
                if type(tokens) is int and tokens>=0:
                    result["prompt_tokens_reported"]=tokens
                content=payload["choices"][0]["message"].get("content") or ""
                positions=[content.find(mark) for mark in marks]
                result["recall_verified"]=all(x>=0 for x in positions) and positions==sorted(positions)
    except (TimeoutError,httpx.HTTPError,ValueError,TypeError,KeyError,IndexError,AttributeError) as exc:
        result["error"]=type(exc).__name__
    result["elapsed_s"]=round(time.monotonic()-start,3)
    return result


def diagnostics(args):
    cfg, _ = load_config(args.config, skip_tools=("session_memory","semantic_navigation"))
    if not cfg.manages("strata") or cfg.inference.backend != "strata":
        raise ValueError("Run on the actual managed Strata inference owner")
    load_key("INFERENCE_API_KEY", required=False)
    exe = executable(cfg.inference.executable)
    env = {k:v for k,v in os.environ.items() if k in ("PATH","HOME","LANG","LC_ALL","XDG_CONFIG_HOME","XDG_DATA_HOME","XDG_CACHE_HOME")}
    version = subprocess.run([exe,"--version"],capture_output=True,env=env,timeout=10,check=True,text=True).stdout.strip()[:256]
    result = {"backend":"strata","version":version,"configured_profile":cfg.inference.profile,
              "configured_model":cfg.inference.model_id,"agent_context":cfg.agent.context,
              "agent_output":cfg.agent.output,"native_context_verified":False,"kv_isolation_verified":False}
    if args.action == "queue-check":
        if not args.idle_confirmed:
            raise ValueError("Confirm the inference server is idle before sending synthetic requests")
        result["queue_check"] = asyncio.run(check_queue(cfg.inference.url,cfg.inference.model_id,
                           os.getenv("INFERENCE_API_KEY"),concurrency=args.concurrency))
    elif args.action == "context-check":
        if not args.idle_confirmed:
            raise ValueError("Confirm server idle before long-context workload")
        result["context_check"] = asyncio.run(check_context(cfg.inference.url,cfg.inference.model_id,
                                     os.getenv("INFERENCE_API_KEY"),input_bytes=args.input_bytes))
    else:
        result["note"] = "Configured context is not measured model-native capacity; qualify backend tokenizer, long-context retrieval, memory and cancellation separately."
    if args.out:
        with Path(args.out).open("x") as file:
            json.dump(result,file,indent=2)
    print(json.dumps(result,indent=2))
    if args.action == "queue-check":
        return 0 if result["queue_check"]["complete"] else 1
    if args.action == "context-check":
        return 0 if result["context_check"]["recall_verified"] and result["context_check"]["prompt_tokens_reported"] is not None else 1
    return 0


def configure(sub):
    parser = sub.add_parser("inference", help="Inspect/qualify the existing backend without changing it")
    cmds = parser.add_subparsers(dest="action",required=True)
    for name in ("queue-check","capacity","context-check"):
        cmd = cmds.add_parser(name)
        cmd.add_argument("--config")
        cmd.add_argument("--out")
        if name == "queue-check":
            cmd.add_argument("--idle-confirmed",action="store_true")
            cmd.add_argument("--concurrency",type=int,default=4)
        elif name == "context-check":
            cmd.add_argument("--idle-confirmed",action="store_true")
            cmd.add_argument("--input-bytes",type=int,required=True)
