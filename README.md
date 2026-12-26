<div align="center">

<img src="docs/harness.svg" alt="Modern Harness — local AI infrastructure" width="900">

**One local AI platform. Any agent. Your models and your knowledge.**

[Step-by-step setup](docs/setup.md) · [Quick start](#quick-start) · [Architecture](ARCHITECTURE.md) · [Server](deployments/server/README.md) · [Worker](deployments/worker/README.md) · [Roadmap](IMPLEMENTATION_PLAN.md)

</div>

## Overview

Modern Harness connects any OpenAI-compatible application to local inference,
persistent knowledge, and monitoring. The Intelligence Gateway enriches
eligible requests with scoped repository context; LiteLLM routes to the
configured inference API. Knowledge uses hybrid retrieval and a local MCP.

All services are placed independently on named machines in one
`~/.config/modern-harness/harness.toml`. A single machine or a distributed
deployment uses the same service graph. OpenCode and its local MCP run in
the hardened nono sandbox; privileged service control stays on the host.

## Quick start

See [deployment setup and migration](docs/deployment.md) first. Examples:
[distributed](deployments/harness.example.toml) and
[single-host](deployments/harness.single.example.toml).

```bash
pip install '.[worker]'
harness deploy plan
harness deploy use-host compute
harness deploy apply --install  # initial Compose build/pull and declared agent tools
harness work .
```

Save keys once with `harness key set`; old private key files are reused.
After initial setup, `harness work .` is the normal developer entry point.
For the OpenCode app: `harness work . --lan`, `harness pair`,
`harness attach`. See [managed worker](docs/worker-managed.md).
Global OpenCode settings remain outside the checkout.

```bash
harness status
harness doctor
harness logs knowledge
harness knowledge stats
harness models
```

The OpenAI-compatible endpoint is the placed gateway URL + `/v1`.
Knowledge Explorer is the placed knowledge URL + `/explorer`.
See [Knowledge](docs/knowledge.md) and [Explorer](docs/knowledge-explorer.md).

## Status

Initial implementation, not a production release. Hybrid dense/BM25 retrieval, lexical symbol lookup, explicit memory, unified local knowledge MCP, managed worker CLI and Knowledge Explorer are included; retrieval quality validation, complete AI tracing, real engine-switch, nono/OpenCode and distributed deployment acceptance remain open. See the [implementation plan](IMPLEMENTATION_PLAN.md). Do not expose this single-tenant stack publicly.

#LocalAI #MCP #RAG #SelfHosted #Observability

## Intelligence Gateway

The same OpenAI-compatible URL now routes through a local intelligence
middleware before internal LiteLLM. Opt in with `gateway.intelligence = true`
and an independent host registration key; `harness work .` automatically
registers the selected checkout, indexes it and enriches eligible model
requests with bounded repository knowledge and optional reviewed/public
references. Tool continuations reuse the reference block without altering
tool ordering. Ordinary API key clients and internal inference requests
remain unaugmented. See [gateway upgrade, usage and acceptance plan](docs/intelligence-gateway.md).
Actual Strata/OpenCode/nono acceptance and autonomous research/learning
quality gates are still open.

## Managed knowledge lifecycle

Optional startup and query-triggered indexing, bounded task context, versioned Serena setup, filtered navigation, compiler-produced SCIP import, isolated operator-driven public research, and evidence-bound candidate extraction with independent review, plus an offline build/test evidence gate. See [setup and acceptance](docs/intelligence-next.md) and the [pilot](docs/intelligence-pilot.md). For one-command operation set `[intelligence.lifecycle] enabled = true` in harness.toml. The [managed knowledge lifecycle](docs/knowledge-lifecycle.md) connects preparation, scoped task checkpoints, offline verification, graph maintenance, curated broker research and pending lesson extraction to `harness work .`. Full target-machine K1–K7 acceptance remains open.

## Consolidated intelligence (E)

See [consolidation and operation](docs/consolidation.md): one scoped retrieval
path, repair-aware incremental synchronization, current graph hints,
trusted session outcomes in Explorer, and a paired same-model benchmark.
No additional required services or MCP installations. Real target-host
acceptance and repeated real coding-task gold runs remain open.

## Live public research

Opt-in scoped automatic gap planning and same-turn public evidence injection,
plus on-demand research through the existing sandboxed Knowledge MCP. No
static topic catalogue is required for discovery. The independent broker
retains its public-only network boundary; private deployments keep live
research disabled. Optional operator-approved source retention reuses the
Knowledge index and Explorer. Optional comparative analysis adds bounded
follow-up queries, source-linked public lesson candidates and conflict-aware
review; approved current findings can be reused across projects. See [live research activation, privacy and
acceptance](docs/live-research.md).


## Reliability and local session memory

The managed agent reconciles approved file changes during terminal and LAN
sessions; Knowledge publishes source generations atomically and recovers
interrupted writes. Public source conflicts can be resolved through explicit
evidence-preserving revisions and independent review. An offline paired
coding benchmark measures actual build/JUnit results with and without scoped
gateway context. See [reliability and measured coding](docs/intelligence-hardening.md).

An optional pinned local Funes CLI adds the `session_memory` MCP, scoped
OpenCode session indexing and bounded historical recall; normal startup
remains `harness work`. No Funes cloud publishing or additional server
placement. See [setup, privacy and acceptance](docs/session-memory.md).
Live model/host acceptance and improvement measurements remain outstanding.


## Declarative Intelligence tool installation

Declare optional Funes/Serena versions in `harness.toml` and run
`harness deploy apply --install` on the agent host. Release checks,
local caches, hash-locked Serena environment, optional verified clangd
archive and transactional host receipts are managed automatically;
ordinary work never installs anything. See
[managed intelligence tools](docs/managed-intelligence-tools.md).
