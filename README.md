<div align="center">

<img src="docs/harness.svg" alt="Modern Harness — local AI infrastructure" width="900">

**One local AI platform. Any agent. Your models and your knowledge.**

[Quick start](#quick-start) · [Architecture](ARCHITECTURE.md) · [Roadmap](IMPLEMENTATION_PLAN.md)

</div>

## Overview

Modern Harness connects coding agents and applications to local inference, persistent knowledge and operational monitoring. No agent framework or cloud account required.

| Layer | Components |
|---|---|
| Inference | llama.cpp or Strata, LiteLLM |
| Knowledge | Qdrant, CPU FastEmbed, REST and MCP |
| Memory | SQLite, explicitly curated notes |
| Monitoring | Prometheus, Grafana, optional Phoenix |
| Clients | OpenCode, Cline, Open WebUI, custom applications |

## Quick start

Requires Docker Compose, Python 3.11+, an OpenAI-compatible inference server and a CPU embedding worker.

```bash
git clone https://github.com/markushocke/modern_harness.git
cd modern_harness
cp .env.example .env
# Edit .env: strong random secrets, inference and embedding endpoints
docker compose up -d
pip install -e .
export HARNESS_API_KEY='your-configured-key'
harness status
harness index /path/to/your/repository
harness search "RPC architecture"
```

See [worker setup](deployments/worker/README.md) for llama.cpp, embeddings and exporters. For a NAS deployment see [server setup](deployments/server/README.md). Use a private LAN or TLS/VPN; default published ports bind to loopback.

## Connect your agent

Configure your client for the gateway at `http://localhost:4000/v1`, model alias `coding`, and MCP at `http://localhost:8001/mcp` with the same bearer key. An [OpenCode example](integrations/opencode/opencode.json) uses the classic provider schema; adapt to your installed version.

| Endpoint | Port |
|---|---:|
| OpenAI gateway | 4000 |
| Knowledge REST / MCP | 8001 |
| Grafana | 3000 |
| Prometheus | 9090 |
| Phoenix (optional) | 6006 |
| Open WebUI (optional) | 3001 |

```bash
docker compose --profile ui --profile tracing up -d
```

## Status

Initial implementation, not a production release. Dense retrieval, explicit memory, CLI and infrastructure configuration are included; hybrid search, complete AI tracing, worker lifecycle and hardware validation remain open. See the [implementation plan](IMPLEMENTATION_PLAN.md). Do not expose this single-tenant stack publicly.

#LocalAI #MCP #RAG #SelfHosted #Observability
