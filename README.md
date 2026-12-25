<div align="center">

<img src="docs/harness.svg" alt="Modern Harness — local AI infrastructure" width="900">

**One local AI platform. Any agent. Your models and your knowledge.**

[Step-by-step setup](docs/setup.md) · [Quick start](#quick-start) · [Architecture](ARCHITECTURE.md) · [Server](deployments/server/README.md) · [Worker](deployments/worker/README.md) · [Roadmap](IMPLEMENTATION_PLAN.md)

</div>

## Overview

Modern Harness connects coding agents and applications to local inference, persistent knowledge and operational monitoring. No agent framework or cloud account required.

| Server | Worker |
| --- | --- |
| Intelligence Gateway · LiteLLM · FastAPI · MCP | llama-swap · llama.cpp / Strata |
| Qdrant · SQLite | FastEmbed |
| Prometheus · Grafana | System / accelerator exporters |
| Optional Phoenix · Open WebUI | Model files and runtime configuration |

Run both roles on one host, or split persistent services and compute across machines. Clients use the same APIs in either topology.

[Explore the architecture →](ARCHITECTURE.md)

## Managed Linux worker

For a single Strata worker plus OpenCode V2, see [all-in-one worker setup](docs/worker-managed.md).
Install the hardened nono profile and non-editable worker package, configure one TOML file,
save the server key once with `harness worker set-key`, then run `harness work .` inside an approved Git checkout.
Put global OpenCode defaults in `~/.config/modern-harness/opencode.json(c)`; genuine project overrides and `AGENTS.md` remain in the checkout. For explicitly approved sibling checkouts, configure a named workspace and run `harness work --workspace NAME` (see [managed worker](docs/worker-managed.md)).
For the optional OpenCode app adapter, configure `[agent.lan]` (private IP or hostname) and run `harness work --workspace NAME --lan`; `harness attach` connects a separate sandboxed TUI, `harness pair` prints a fresh native QR, and `harness lan-check` verifies the live native pairing protocol. See [LAN configuration and acceptance](docs/worker-managed.md#optional-opencode-app-lan). Real mobile/nono acceptance is pending.
The NAS uses `HARNESS_WORKER_HOST` in its `.env`; the worker uses `server.host` (or
`HARNESS_SERVER_HOST`). Endpoints and default monitoring targets are derived automatically. Host services are managed by
systemd; OpenCode and the local MCP run inside nono. Inspect stored knowledge at
`http://<server>:8001/explorer` or via `harness knowledge stats`.
See [Knowledge Explorer](docs/knowledge-explorer.md).

## Quick start

Start the [worker](deployments/worker/README.md) first, then configure the [server](deployments/server/README.md). The [complete setup guide](docs/setup.md) covers prerequisites and acceptance checks.

```bash
git clone https://github.com/markushocke/modern_harness.git
cd modern_harness
cp .env.example .env
# Configure strong secrets, backend model ID and HARNESS_WORKER_HOST.
docker compose up -d --build
pip install -e .
export HARNESS_API_KEY='your-configured-key'
harness status
harness index /path/to/your/repository
harness search "RPC architecture"
harness symbol "RuntimeDatabase::prepare_publication"
```

Follow [worker setup](deployments/worker/README.md) for inference, embeddings and exporters, and [server setup](deployments/server/README.md) for networking and persistence. Default server ports bind to loopback. Use a trusted network or TLS/VPN for distributed operation.

## Connect your agent

Use the gateway at `http://localhost:4000/v1`, model aliases `coding-dense` (llama.cpp), `coding-fast` (Strata), or `coding` (default), and MCP at `http://localhost:8001/mcp` with the configured bearer key. For distributed operation replace localhost with the server address. The [classic OpenCode example](integrations/opencode/opencode.json) uses the V1 provider/remote MCP schema. For V2, merge the [MCP configuration](integrations/opencode/opencode-v2-mcp.json) with your existing inference provider. The V2 local `harness_knowledge` MCP provides eleven workspace-aware tools for reading, indexing and explicit notes via authenticated REST; see [Knowledge](docs/knowledge.md).

| Server endpoint | Port |
| --- | ---: |
| OpenAI gateway | 4000 |
| Knowledge REST / MCP | 8001 |
| Grafana / Prometheus | 3000 / 9090 |
| Phoenix / Open WebUI (optional) | 6006 / 3001 |

```bash
docker compose --profile ui --profile tracing up -d
```

[Knowledge and retrieval guide](docs/knowledge.md)

## Switch inference engines

```bash
opencode --model harness/coding-dense
opencode --model harness/coding-fast
harness benchmark coding-dense coding-fast coding-dense --tools
```

llama-swap starts and stops the selected engine on demand; use one model per session. See [worker lifecycle setup](deployments/worker/llama-swap/README.md).

## Status

Initial implementation, not a production release. Hybrid dense/BM25 retrieval, lexical symbol lookup, explicit memory, unified local knowledge MCP, managed worker CLI and Knowledge Explorer are included; retrieval quality validation, complete AI tracing, real engine-switch, nono/OpenCode and distributed deployment acceptance remain open. See the [implementation plan](IMPLEMENTATION_PLAN.md). Do not expose this single-tenant stack publicly.

#LocalAI #MCP #RAG #SelfHosted #Observability

## Intelligence Gateway

The same OpenAI-compatible URL now routes through a local intelligence
middleware before internal LiteLLM. Opt in with `server.intelligence = true`
and an independent host registration key; `harness work .` automatically
registers the selected checkout, indexes it and enriches eligible model
requests with bounded repository knowledge and optional reviewed/public
references. Tool continuations reuse the reference block without altering
tool ordering. Ordinary API key clients and internal inference requests
remain unaugmented. See [gateway upgrade, usage and acceptance plan](docs/intelligence-gateway.md).
Actual Strata/OpenCode/nono acceptance and autonomous research/learning
quality gates are still open.

## Managed knowledge lifecycle

Optional startup and query-triggered indexing, bounded task context, versioned Serena setup, filtered navigation, compiler-produced SCIP import, isolated operator-driven public research, and evidence-bound candidate extraction with independent review, plus an offline build/test evidence gate. See [setup and acceptance](docs/intelligence-next.md) and the [pilot](docs/intelligence-pilot.md). For one-command operation set `[intelligence.lifecycle] enabled = true` in worker.toml. The [managed knowledge lifecycle](docs/knowledge-lifecycle.md) connects preparation, scoped task checkpoints, offline verification, graph maintenance, curated broker research and pending lesson extraction to `harness work .`. Full target-machine K1–K7 acceptance remains open.
