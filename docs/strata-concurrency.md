# Strata serving concurrency — diagnostic and acceptance

[Docs](README.md) · [Long context](long-context.md) · [Qualification](qualification.md)

```mermaid
flowchart LR
    A["Project A"] --> G["Gateway"]
    B["Project B"] --> G
    G --> R["LiteLLM routing"]
    R --> S["Strata native scheduling"]
    S --> M["Local model / KV"]
```

Harness does not impose a new inference scheduler. Verify actual concurrent admission and completion at the backend; request-level observations do not establish physical KV isolation.

**Status:** source/documentation check complete; actual installed host not
tested by this repository review. This is operational diagnostics against an
idle running inference server, not a special Harness project mode or a new
scheduler.

## Ownership decision

Strata owns inference admission, queueing, batching, resource and native KV
management. LiteLLM routes configured aliases to the approved OpenAI-compatible
backend. The Intelligence Gateway owns project authorization, retrieval,
research budgets, correlation and client timeout policy. Do not layer another
inference queue over the backend without measured evidence of a concrete
problem. Independent project sessions must be able to wait for the backend
without holding an exclusive lifecycle lock across ordinary work; maintenance
requiring exclusive inference remains separately coordinated.

Current Harness renders the routing configuration with a 600-second timeout
and no retries, with no explicit LiteLLM queue or per-project request cap.
It starts the configured Strata profile via `strata serve --profile NAME`.
The actual profile, executable/engine versions, slot count, queue capacity
and scheduler behavior are deployment properties, not known from this source.

The current upstream [Strata batching guide](https://github.com/Niko1221/Strata/blob/main/docs/BATCHING.md)
describes default single-request serving with waiting requests; parallel slots
are opt-in and model/engine dependent. The current [terminal guide](https://github.com/Niko1221/Strata/blob/main/docs/TERMINAL.md)
describes native `max_queue` / `queue_timeout`, serving diagnostics and
requested vs effective slots. A [reported HTTP FIFO serialization issue](https://github.com/Niko1221/Strata/issues/8892)
is a reason to measure the actual installed version rather than infer
batching from an engine command line. It is not evidence that the user's
current build has that issue. Legacy releases may not expose newer flags,
telemetry or suites. No native settings are changed by this plan.

## Immediate, read-only host inspection

On the managed inference worker under the same operator and Python environment
as Harness:

```sh
python3 - <<'PY'
from modern_harness.worker_config import load_config
cfg, _ = load_config(skip_tools=("session_memory", "semantic_navigation"))
print("backend:", cfg.inference.backend)
print("executable:", cfg.inference.executable)
print("profile:", cfg.inference.profile)
print("endpoint:", cfg.inference.url)
print("model:", cfg.inference.model_id)
PY
strata --version
strata bench run --help
```

Inspect the configured profile's effective plan without changing it:
`strata serve --profile NAME --plan`. Match the installed executable and actual
running server, not another checkout or a dormant profile. Redact private paths
before sharing reports. For current versions, compare the effective reported
slots and queue/admission fields with the plan. Do not enable more slots or
alter worker configuration simply to make the check pass.

## Live check (explicit operator action; model idle)

The managed worker now includes a portable direct HTTP diagnostic:

```sh
harness inference queue-check --idle-confirmed --concurrency 4 --out strata-queue.json
```

This performs the baseline/concurrent/recovery check below, without claiming native queue wait or batching. Compare it with the installed native Strata suite/telemetry.

Finish other inference users first. This intentionally generates synthetic
requests on the existing server; it can evict cached conversation state, so do
not use it during active agent work. No model loads/restarts, no private prompts,
no public research and no project data writes are requested.

Use the upstream serving-smoke suite if supported by the installed version.
The following reads the existing Harness configuration and local inference
credential, runs the configured executable against the running direct backend
URL, and keeps the key out of argv/results. It does not go through LiteLLM or
the Intelligence Gateway. Run it on the inference owner; the URL form avoids
starting a profile as part of the test.

```sh
python3 - <<'PY'
import os
import subprocess
from datetime import datetime, timezone
from modern_harness.worker_config import load_config
from modern_harness.credentials import load_key
cfg, _ = load_config(skip_tools=("session_memory", "semantic_navigation"))
if cfg.inference.backend != "strata" or not cfg.manages("strata"):
    raise SystemExit("Run on the actual managed Strata inference owner")
load_key("INFERENCE_API_KEY", required=False)
allowed = {"PATH", "HOME", "LANG", "LC_ALL", "XDG_CONFIG_HOME",
           "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME",
           "STRATA_PROFILE_DIR", "SSL_CERT_FILE", "SSL_CERT_DIR"}
env = {k: v for k, v in os.environ.items() if k in allowed}
if os.environ.get("INFERENCE_API_KEY"):
    env["STRATA_API_KEY"] = os.environ["INFERENCE_API_KEY"]
out = "strata-queue-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
argv = [os.path.expanduser(cfg.inference.executable), "bench", "run",
        "--url", cfg.inference.url, "--suite", "serving-smoke",
        "--concurrency", "4", "--out", out]
subprocess.run(argv, env=env, check=True)
print("Report:", out + "/results.json")
PY
```

The documented suite warms up, runs a two-request serial phase and a mixed
concurrent streaming phase, and records client time-to-first-token (TTFT),
elapsed times, usage and backend telemetry where available. It requires a
loaded instance and supported telemetry. If the installed version lacks this
suite, do not upgrade implicitly or substitute another backend: do the
following small compatible HTTP check against the configured direct endpoint.

```sh
python3 - <<'PY'
import asyncio
import json
import os
import secrets
import time
import httpx
from modern_harness.worker_config import load_config
from modern_harness.credentials import load_key

cfg, _ = load_config(skip_tools=("session_memory", "semantic_navigation"))
if cfg.inference.backend != "strata" or not cfg.manages("strata"):
    raise SystemExit("Run on the actual managed Strata inference owner")
load_key("INFERENCE_API_KEY", required=False)
headers = {}
if os.environ.get("INFERENCE_API_KEY"):
    headers["Authorization"] = "Bearer " + os.environ["INFERENCE_API_KEY"]

async def main():
    async with httpx.AsyncClient(base_url=cfg.inference.url,
            headers=headers, trust_env=False, follow_redirects=False,
            timeout=httpx.Timeout(120, connect=5)) as http:
        async def sample(number, origin):
            start = time.monotonic()
            row = {"request": number, "start_s": round(start-origin, 3)}
            body = {"model": cfg.inference.model_id, "stream": True,
                    "max_tokens": 128, "temperature": 0,
                    "messages": [{"role": "user", "content":
                    f"Test {secrets.token_hex(4)}. List 150 different everyday "
                    "objects, one per line. No introduction."}]}
            first = None
            finished = done = False
            try:
                async with asyncio.timeout(150):
                    async with http.stream("POST", "/v1/chat/completions",
                                           json=body) as response:
                        row["http"] = response.status_code
                        row["headers_s"] = round(time.monotonic()-origin, 3)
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
                                row["sse_error"] = True
                                break
                            for choice in event.get("choices", []):
                                delta = choice.get("delta") or {}
                                if first is None and (delta.get("content") or
                                        delta.get("reasoning_content")):
                                    first = time.monotonic()
                                    row["first_token_s"] = round(first-origin, 3)
                                    row["ttft_s"] = round(first-start, 3)
                                if choice.get("finish_reason") is not None:
                                    finished = True
                row["complete"] = bool(finished and done and first is not None
                                       and not row.get("sse_error"))
            except (TimeoutError, httpx.HTTPError, ValueError, TypeError, AttributeError) as exc:
                row.update(complete=False, error=type(exc).__name__)
            row["end_s"] = round(time.monotonic()-origin, 3)
            row["elapsed_s"] = round(time.monotonic()-start, 3)
            return row

        # A fresh prompt on every request avoids whole-prompt replay.
        baseline = await sample("single", time.monotonic())
        if not baseline.get("complete"):
            print(json.dumps({"baseline": baseline, "parallel": []}, indent=2))
            raise SystemExit("Single request did not complete")
        origin = time.monotonic()
        parallel = await asyncio.gather(*(sample(i, origin) for i in range(1, 5)))
        recovery = await sample("recovery", time.monotonic())
        print(json.dumps({"baseline": baseline, "parallel": parallel,
                          "recovery": recovery}, indent=2))
        if not all(row["complete"] for row in [*parallel, recovery]):
            raise SystemExit(1)

asyncio.run(main())
PY
```

The fallback logs client-observed times and completion only, not queue wait
separate from prefill, token count, backend batch occupancy or proven fairness.
Use native telemetry/status in a separate trusted monitor where available; do
not infer active slots merely from HTTP 200 or early SSE headers. A first
token later than the previous completion is consistent with serialized
serving; overlapping generation windows may be consistent with batching,
but only actual server/engine evidence confirms the scheduler. The synthetic
test may generate different token counts; compare using usage/backend evidence
before drawing throughput conclusions.

## Acceptance and follow-through

Run direct checks at concurrency 1, 2 and 4 (then above effective slots only
in explicitly scheduled maintenance). Retain result JSON, installed version,
profile revision, reported effective slots, queue/rejection/timeouts, memory,
token rates, TTFT and completion for each request. Require no lost/duplicated
or cross-session outputs, no unexpected transport errors, settled requests
and a successful subsequent request. Test long-vs-short/side requests and
cancellation, not only throughput. Use the documented
`parallel-mixed-v1`, `parallel-overload-v1`, `parallel-cancel-v1` and
`parallel-prefill-cancel-v1` on supporting versions only when their explicit
queue/slot preconditions and operator idle confirmation hold. Do not change
admission settings or deliberately overload an active worker to run a suite.

In the integrated project acceptance, test the same concurrent demand through
the standard Harness/LiteLLM route and two authenticated scoped project
sessions, including research and client disconnect. Distinguish backend queue
wait from pre-research and gateway/header latency; verify the existing bounded
client/backend timeout contract under observed queued delay and ensure one
project's cancellation does not affect the other. Direct acceptance is not
proof that the end-to-end route is correct. Native telemetry values unavailable
on legacy builds remain unavailable rather than being fabricated.

If native admission/queue/cancellation is adequate, keep it without additional
scheduling. If latency or refusals are excessive, first inspect native slots,
admission, queue-timeout, effective configuration and memory pressure; only
then assess whether project-level fairness/admission policy is necessary.
Never modify or restart the inference service implicitly as a result of a
diagnostic.
