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

from .deployment_model import load_topology, local_host
from .context_limits import MAX_CONTEXT_TOKENS, context_ceiling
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


async def inspect_capacity(url, model, key, *, transport=None):
    """Report only explicit metadata from the selected direct model endpoint."""
    report = {"model_present": None, "metadata_context_tokens": {},
              "reported_context_limit": None, "native_context_verified": False}
    try:
        async with httpx.AsyncClient(base_url=url, headers={"Authorization": "Bearer " + key} if key else {},
                                     follow_redirects=False, trust_env=False, transport=transport,
                                     timeout=httpx.Timeout(10, connect=5)) as http:
            async with http.stream("GET", "/v1/models") as response:
                report["http"] = response.status_code
                response.raise_for_status()
                raw = bytearray()
                async for part in response.aiter_bytes():
                    if len(raw) + len(part) > 1024*1024:
                        raise ValueError("Oversized model metadata")
                    raw.extend(part)
        models = json.loads(raw)["data"]
        selected = [item for item in models if isinstance(item, dict) and item.get("id") == model]
        report["model_present"] = bool(selected)
        if len(selected) == 1:
            item = selected[0]
            fields = ("context_length", "max_context_length", "max_model_len", "context_window")
            reported = {field:item[field] for field in fields
                        if type(item.get(field)) is int and 0 < item[field] <= 2**31-1}
            report["metadata_context_tokens"] = reported
            if reported:
                # The smallest declared value is the conservative ceiling;
                # conflicting values remain visible, not averaged or hidden.
                report["reported_context_limit"] = min(reported.values())
                report["metadata_conflict"] = len(set(reported.values())) > 1
    except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError) as exc:
        report["error"] = type(exc).__name__
    return report


def context_probe(*, input_bytes=None, input_tokens=None, tokenizer=None):
    """Generate an explicit workload, never download a tokenizer or a model."""
    if (input_bytes is None) == (input_tokens is None):
        raise ValueError("Choose exactly one byte or tokenizer-based workload")
    if input_bytes is not None and not 4096 <= input_bytes <= 6_000_000:
        raise ValueError("Choose 4096..6000000 input bytes explicitly")
    if input_tokens is not None and (tokenizer is None or not 4096 <= input_tokens < MAX_CONTEXT_TOKENS-128):
        raise ValueError("Token workload requires a local tokenizer and 4096..1048447 input tokens")
    marks = [secrets.token_hex(8) for _ in range(3)]
    filler = "A quiet orchard contains rows of apple trees, a wooden fence, and a narrow gravel path. "
    def question(size):
        segment = (filler * (size//(2*len(filler))+1))[:size//2]
        return chr(10).join([f"START={marks[0]}", segment, f"MIDDLE={marks[1]}", segment,
                                f"END={marks[2]}",
                                "Return exactly the three marker values START, MIDDLE, END in that order."])
    if input_bytes is not None:
        text = question(input_bytes)
        return text, marks, tokenizer(text) if tokenizer else None
    # Size by a sample, then correct using the actual tokenizer. Reserve a
    # little slack for integer boundaries; never send an over-target prompt.
    sample_size = 8192
    sample_tokens = tokenizer(question(sample_size))
    empty = tokenizer(question(0))
    if sample_tokens <= empty:
        raise ValueError("Tokenizer cannot measure the synthetic workload")
    size = int(sample_size*(input_tokens-empty)/(sample_tokens-empty))
    for _ in range(8):
        if not 0 < size <= 24*1024*1024:
            raise ValueError("Tokenizer workload exceeds bounded probe size")
        text = question(size)
        measured = tokenizer(text)
        if input_tokens-max(16, input_tokens//1000) <= measured <= input_tokens:
            return text, marks, measured
        size = int(size * (input_tokens-8-empty)/max(1,measured-empty))
    raise ValueError("Could not construct a bounded tokenizer workload close to target")


async def check_context(url, model, key, *, input_bytes=None, input_tokens=None,
                        tokenizer=None, timeout=900, output_tokens=128, transport=None):
    """Three fresh nonces distributed throughout a synthetic prompt.

    Reported usage and recall are evidence for this workload, not proof of
    native maximum, actual chat template, or physical KV isolation.
    """
    if not 128 <= output_tokens <= 8192:
        raise ValueError("Choose 128..8192 output tokens for the nonce-recall probe")
    question, marks, measured = context_probe(input_bytes=input_bytes, input_tokens=input_tokens, tokenizer=tokenizer)
    data = {"model":model,"messages":[{"role":"user","content":question}],
            "stream":False,"temperature":0,"max_tokens":output_tokens}
    result = {"input_bytes":len(question.encode()),"requested_input_tokens":input_tokens,
              "local_text_tokens":measured,"prompt_tokens_reported":None,
              "output_limit":output_tokens,"reported_usage_consistent":None,
              "recall_verified":False,"kv_isolation_verified":False}
    start=time.monotonic()
    try:
        async with httpx.AsyncClient(base_url=url, headers={"Authorization":"Bearer "+key} if key else {},
                                     follow_redirects=False, trust_env=False, transport=transport,
                                     timeout=httpx.Timeout(timeout,connect=5)) as http:
            async with asyncio.timeout(timeout):
                r=await http.post("/v1/chat/completions",json=data)
                result["http"]=r.status_code
                r.raise_for_status()
                payload=r.json()
                usage=payload.get("usage") or {}
                tokens=usage.get("prompt_tokens")
                if type(tokens) is int and tokens>=0:
                    result["prompt_tokens_reported"]=tokens
                    if measured is not None:
                        result["reported_usage_consistent"] = tokens + max(16, measured//1000) >= measured
                content=payload["choices"][0]["message"].get("content") or ""
                positions=[content.find(mark) for mark in marks]
                result["recall_verified"]=all(x>=0 for x in positions) and positions==sorted(positions)
    except (TimeoutError,httpx.HTTPError,ValueError,TypeError,KeyError,IndexError,AttributeError) as exc:
        result["error"]=type(exc).__name__
    result["elapsed_s"]=round(time.monotonic()-start,3)
    return result


def diagnostics(args):
    topology, _ = load_topology(args.config)
    if args.action=="vision-check":
        from .vision_probe import run
        return run(args,topology)
    host = local_host(topology)
    if "inference" not in topology.placement or topology.placement["inference"].host != host:
        raise ValueError("Run on the placed inference owner, not necessarily the agent host")
    cfg = topology.worker_config(host, resolve_tools=False)
    load_key("INFERENCE_API_KEY", required=False)
    key = os.getenv("INFERENCE_API_KEY")
    version = None
    if cfg.manages("strata") and cfg.inference.backend == "strata":
        try:
            exe = executable(cfg.inference.executable)
            env = {k:v for k,v in os.environ.items() if k in ("PATH","HOME","LANG","LC_ALL","XDG_CONFIG_HOME","XDG_DATA_HOME","XDG_CACHE_HOME")}
            proc = subprocess.run([exe,"--version"],capture_output=True,env=env,timeout=10,check=True,text=True)
            version = (proc.stdout or proc.stderr).strip()[:256] or None
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
    result = {"backend":cfg.inference.backend,"version":version,"configured_profile":cfg.inference.profile,
              "configured_model":cfg.inference.model_id,"agent_context":cfg.agent.context,
              "agent_output":cfg.agent.output,"declared_inference_context":cfg.inference.context_limit,
              "configured_ceiling":context_ceiling(cfg.inference.context_limit),
              "native_context_verified":False,"kv_isolation_verified":False}
    if args.action == "queue-check":
        if not args.idle_confirmed or cfg.inference.backend != "strata" or not cfg.manages("strata"):
            raise ValueError("Confirm managed Strata inference server is idle before synthetic queue requests")
        result["queue_check"] = asyncio.run(check_queue(cfg.inference.url,cfg.inference.model_id,
                           key,concurrency=args.concurrency))
    elif args.action == "context-check":
        if not args.idle_confirmed:
            raise ValueError("Confirm server idle before long-context workload")
        tokenizer = None
        if args.tokenizer or args.tokenizer_sha256:
            if not args.tokenizer or not args.tokenizer_sha256:
                raise ValueError("Supply both --tokenizer and --tokenizer-sha256")
            from .tokenizer_budget import OfflineTokenizer
            tokenizer = OfflineTokenizer(args.tokenizer, args.tokenizer_sha256)
        if args.input_tokens is not None and args.input_tokens + args.output_tokens + 1024 >= result["configured_ceiling"]:
            raise ValueError("Token probe plus output must fit the declared inference ceiling; leave chat-template overhead")
        result["context_check"] = asyncio.run(check_context(cfg.inference.url,cfg.inference.model_id,
                                     key,input_bytes=args.input_bytes,input_tokens=args.input_tokens,
                                     tokenizer=tokenizer, timeout=cfg.inference.request_timeout_seconds, output_tokens=args.output_tokens))
    else:
        metadata = asyncio.run(inspect_capacity(cfg.inference.url,cfg.inference.model_id,key))
        result["endpoint"] = metadata
        reported = metadata["reported_context_limit"]
        result["configured_agent_vs_reported"] = ("unknown" if reported is None else
                 "exceeds_reported" if cfg.agent.context > reported else "within_reported")
        result["note"] = "Endpoint model metadata and owner declaration are not measured native capacity."
    if args.out:
        with Path(args.out).open("x") as file:
            json.dump(result,file,indent=2)
    print(json.dumps(result,indent=2))
    if args.action == "queue-check":
        return 0 if result["queue_check"]["complete"] else 1
    if args.action == "context-check":
        check = result["context_check"]
        return 0 if (check["recall_verified"] and check["prompt_tokens_reported"] is not None and
                     check["reported_usage_consistent"] is not False) else 1
    return 1 if result["endpoint"].get("error") or result["endpoint"].get("model_present") is False else 0


def configure(sub):
    parser = sub.add_parser("inference", help="Inspect/qualify the existing backend without changing it")
    cmds = parser.add_subparsers(dest="action",required=True)
    for name in ("queue-check","capacity","context-check","vision-check"):
        cmd = cmds.add_parser(name)
        cmd.add_argument("--config")
        cmd.add_argument("--out")
        if name == "vision-check":
            cmd.add_argument("--alias",required=True)
            cmd.add_argument("--idle-confirmed",action="store_true",required=True)
        elif name == "queue-check":
            cmd.add_argument("--idle-confirmed",action="store_true")
            cmd.add_argument("--concurrency",type=int,default=4)
        elif name == "context-check":
            cmd.add_argument("--idle-confirmed",action="store_true")
            size = cmd.add_mutually_exclusive_group(required=True)
            size.add_argument("--input-bytes",type=int)
            size.add_argument("--input-tokens",type=int)
            cmd.add_argument("--tokenizer")
            cmd.add_argument("--tokenizer-sha256")
            cmd.add_argument("--output-tokens",type=int,default=128)
