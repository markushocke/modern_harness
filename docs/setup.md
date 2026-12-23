# Step-by-step setup

## 0. Choose topology

Use a standalone host or a server plus worker. Clients need the server URL; the server needs the worker URL. Worker ports 8080 (inference) and 8081 (embeddings) must be reachable by the server containers. Never expose the stack publicly.

## 1. Prerequisites

- Server: Git, Docker Engine and Compose, persistent local storage.
- Worker: compatible runtime/drivers, llama.cpp and/or Strata, model weights, Python 3.11+, llama-swap for multi-engine operation.
- Client: Git, Python 3.11+ for the CLI, an agent such as OpenCode.
- Generate separate random secrets for gateway, inference proxy and Grafana. Use a private network or TLS/VPN.

Clone this repository on each relevant host.

## 2. Worker

Follow [worker setup](../deployments/worker/README.md) and [llama-swap setup](../deployments/worker/llama-swap/README.md). Install and independently validate each inference engine, then stop it and start llama-swap. For a single backend, skip llama-swap and use the single gateway configuration. Start the embedding service and verify its vector dimension and hybrid endpoint. Install optional metrics exporters.

## 3. Server

Follow [server setup](../deployments/server/README.md). Copy .env.example to .env, set `HARNESS_WORKER_HOST`, model IDs and secrets (Compose derives the URLs). For a fresh direct Strata setup use `sh deployments/server/init-env.sh WORKER_HOST MODEL_ID BIND_IP`. For direct single-engine operation set GATEWAY_CONFIG=./config/litellm.single.yaml and INFERENCE_MODEL to the actual model ID. Prometheus derives the standard worker targets from the same host; set the metrics path if needed. Run docker compose up -d --build.

## 4. Client

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e .
export HARNESS_API_KEY='your-server-key'
export HARNESS_SERVER_HOST=127.0.0.1
harness models
```

Replace loopback with the server address for distributed operation. For the managed worker, set `server.host` once in worker.toml and run `harness worker set-key` instead of exporting the variables every session. Adapt the [OpenCode config](../integrations/opencode/opencode.json) to your installed CLI version and backend context/output limits; preserve existing user configuration. Start the desired model:

```bash
opencode --model harness/coding-dense
opencode --model harness/coding-fast
```

Use one session at a time for exclusive compute. The coding alias selects the dense engine by default.

## 5. Acceptance checks

```bash
harness benchmark coding-dense coding-fast coding-dense --repetitions 2 --tools
harness index /path/to/approved/repository
harness search "RPC architecture"
harness symbol "RuntimeDatabase::prepare_publication"
```

The benchmark uses streamed requests and reports time to first generated text, elapsed time, token usage when returned, and end-to-end throughput including model load/prefill. First samples may be cold; second samples may benefit from cache. It does not measure pure decode speed or code quality. Tool-call checks intentionally fail if structured required tool calls are unsupported. For a single engine benchmark coding instead.

Check the llama-swap running-model status and actual device/process memory after each engine switch, both directions, and after TTL. Check that no orphan engine remains. Verify the client can list and call MCP tools with the configured bearer key. Confirm Grafana receives worker and knowledge metrics; missing optional exporters are expected. Open llama-swap Activity for model-specific token rates. Grafana's optional direct llama.cpp panels remain empty in proxy mode; the proxy does not export the upstream llama.cpp metric names. The Prometheus container receives the worker inference key as a Compose secret. In direct mode a bearer header is still sent; ensure it matches the backend's configuration. Verify data survives a server restart. Do not call upstream paths that trigger loads from monitoring.

## 6. Troubleshooting and open prerequisites

| Symptom | Check |
| --- | --- |
| Model not found | Gateway alias, swap model ID, Strata actual ID |
| Startup timeout | Model downloaded, profile configured, foreground process, health check, 600s gateway timeout |
| Out of memory | Other engine stopped, context/quantization, no unmanaged accelerator processes |
| Worker unreachable | Bind interface, firewall, Docker host-gateway address |
| MCP 401/421 | Bearer key, trusted host/origin policy and reverse proxy |
| Embedding mismatch | Same model and dimension on both hosts, rebuild index |
| Metrics missing | Exporter installed, scrape target and authentication, backend-specific metric names |

Real backend versions, model files, accelerator configuration, firewall/TLS, and Strata profile must be supplied by the operator. End-to-end acceptance remains a deployment task. See the [roadmap](../IMPLEMENTATION_PLAN.md) for missing features and validation.
