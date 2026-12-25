# Architecture

Modern Harness separates persistent AI infrastructure from compute-intensive execution. Clients use stable APIs regardless of the deployment topology.

![Modern Harness — clients, server and worker, with API, storage and monitoring flows](docs/architecture.svg)

## Responsibilities

| Server — persistent services | Worker — compute services |
| --- | --- |
| Intelligence Gateway: public API, scoped context; private LiteLLM: model aliases | llama-swap: exclusive engine lifecycle; llama.cpp / Strata: inference |
| FastAPI / MCP: knowledge access and memory tools | FastEmbed: embedding generation |
| Qdrant: hybrid vector index and source metadata | System and accelerator exporters |
| SQLite: explicitly curated notes | Backend-specific model files and runtime settings |
| Prometheus / Grafana: metrics and dashboards | Local indexing CLI / unified stdio Knowledge MCP |
| Optional Open WebUI and Phoenix | No required persistent application database |

The indexing CLI may run on any machine with access to the source files. It tracks file hashes and submits changed fragments to the server. The knowledge service requests embeddings from the worker and owns the index. Agents retrieve relevant fragments through MCP or REST; source files remain authoritative. A local stdio MCP process on the agent's machine exposes scoped repository indexing, retrieval, inventory and explicit notes using the same authenticated server REST API. It derives the Git root from its workspace; no remote filesystem access is needed.

## Interfaces

| Interface | Direction | Default port |
| --- | --- | ---: |
| OpenAI-compatible API | Client → gateway | 4000 |
| REST / streamable HTTP MCP | Client → knowledge service | 8001 |
| OpenAI-compatible inference | Gateway → llama-swap | 8080 |
| OpenAI-compatible embeddings | Knowledge service / gateway → worker | 8081 |
| Prometheus metrics | Server → worker exporters | 9100 / 9835 |
| Dashboards | Browser → server | 3000 |

## Transparent request enrichment

The [Intelligence Gateway](docs/intelligence-gateway.md) exposes the unchanged
local OpenAI-compatible URL. Managed workers can enroll their approved checkout
IDs using an independent host credential; the gateway then retrieves indexed
references automatically for eligible text turns, while generic existing-key
clients remain unaugmented. It never grants access from prompts/headers or
executes client tools. LiteLLM stays on the private Compose network. See the
linked architecture and acceptance gates for the exact API surface and limits.

## Engine switching

```mermaid
flowchart LR
  C[Client] --> I[Intelligence Gateway :4000]
  I --> G[Private LiteLLM]
  G --> S[llama-swap :8080]
  S -->|coding-dense| D[llama.cpp :8082]
  S -->|coding-fast| F[Strata :8083]
  D --> R[Shared compute resources]
  F --> R
```

Only one engine runs at a time under the default exclusive policy. Model-specific child ports remain loopback-only. The gateway exposes stable aliases, while llama-swap owns process startup, readiness, shutdown and idle unloading. The embedding service is independent. A direct single-engine configuration remains available.

## Deployment

- **Standalone:** server containers and worker processes on one host.
- **Distributed:** a persistent server and a separate compute host connected over a private network.

[Server setup](deployments/server/README.md) · [Worker setup](deployments/worker/README.md)

## Design boundaries

- No agent runtime, framework dependency or remote shell execution service.
- Single-tenant trust model: authenticated knowledge clients share one index. Isolate deployments for separate trust domains.
- Keep internal services private; use a trusted network, TLS or VPN and explicit access controls.
- Phoenix is optional; end-to-end tracing and optional host wake-up are not yet implemented; actual engine-switch behavior needs deployment validation.

See [implementation status](IMPLEMENTATION_PLAN.md).


## Managed Linux worker

The [managed worker](docs/worker-managed.md) uses systemd user services for direct
Strata, embeddings and optional exporters. One TOML generates the V2 OpenCode
provider and local `harness_knowledge` MCP configuration. nono confines OpenCode
and child tools, including local MCP, with a host IPC denial canary. The optional
legacy llama-swap deployment is independent; do not co-run engines.

The [Knowledge Explorer](docs/knowledge-explorer.md) is served by Knowledge at
`/explorer` and uses the same authenticated inventory/search/notes APIs. Legacy
unscoped data is retained. Checkout IDs are retrieval scopes, not authorization.
