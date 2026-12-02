<div align="center">

<img src="docs/harness.svg" alt="Modern Harness — local AI infrastructure" width="900">

**One local AI platform. Any agent. Your models and your knowledge.**

[Quick start](#quick-start) · [Architecture](ARCHITECTURE.md) · [Server](deployments/server/README.md) · [Worker](deployments/worker/README.md) · [Roadmap](IMPLEMENTATION_PLAN.md)

</div>

## Overview

Modern Harness connects coding agents and applications to local inference, persistent knowledge and operational monitoring. No agent framework or cloud account required.

| Server | Worker |
| --- | --- |
| LiteLLM · FastAPI · MCP | llama.cpp or Strata |
| Qdrant · SQLite | FastEmbed |
| Prometheus · Grafana | System / accelerator exporters |
| Optional Phoenix · Open WebUI | Model files and runtime configuration |

Run both roles on one host, or split persistent services and compute across machines. Clients use the same APIs in either topology.

[Explore the architecture →](ARCHITECTURE.md)

## Quick start

Requires Docker Compose, Python 3.11+, an OpenAI-compatible inference backend and an embedding worker.

```bash
git clone https://github.com/markushocke/modern_harness.git
cd modern_harness
cp .env.example .env
# Configure strong secrets, backend model ID and worker endpoints.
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

Use the gateway at `http://localhost:4000/v1`, model alias `coding`, and MCP at `http://localhost:8001/mcp` with the configured bearer key. For distributed operation replace localhost with the server address. The [OpenCode example](integrations/opencode/opencode.json) uses the classic provider schema; adapt to your installed version.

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

## Status

Initial implementation, not a production release. Hybrid dense/BM25 retrieval, lexical symbol lookup, explicit memory, CLI and infrastructure configuration are included; retrieval quality validation, complete AI tracing, worker lifecycle and deployment validation remain open. See the [implementation plan](IMPLEMENTATION_PLAN.md). Do not expose this single-tenant stack publicly.

#LocalAI #MCP #RAG #SelfHosted #Observability
