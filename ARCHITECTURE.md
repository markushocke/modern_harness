# Architecture

[Home](README.md) · [Deployment](docs/deployment.md) · [Projects](docs/project-operations.md) · [Implementation status](IMPLEMENTATION_PLAN.md)

![Modern Harness — separate agent, trusted services and local inference, with scoped data flows](docs/architecture.svg)

Modern Harness keeps **execution**, **inference** and **persistent knowledge** separate. The same logical topology works on one Linux machine or across a private network.

## Components and trust

| Layer | Responsibility | Does not do |
| --- | --- | --- |
| Agent | OpenCode in nono; local MCP; approved project files/tools | Own backend/admin credentials or privileged sockets |
| Gateway | One OpenAI-compatible API, scoped context, optional goal/research/review | Execute client tools or schedule native inference |
| Routing | LiteLLM maps approved aliases to placed endpoints | Accept arbitrary model URLs from requests |
| Inference | Local model and native context, KV/cache and queue | Automatically expand model capacity |
| Knowledge | Project namespaces, hybrid Qdrant index, SQLite visibility and memory | Replace authoritative source code |
| Research | Optional isolated broker, SearXNG, bounded public fetch | Give the agent arbitrary internet access |
| Observability | Project event export, Prometheus, optional Grafana | Prove complete or tamper-proof coverage |

## A request, from prompt to answer

```mermaid
sequenceDiagram
    participant A as Sandboxed agent
    participant G as Intelligence Gateway
    participant K as Knowledge
    participant R as Public research broker
    participant L as LiteLLM
    participant M as Local model
    A->>G: Scoped completion request
    opt Eligible context retrieval
        G->>K: Approved project references
        K-->>G: Relevant fragments
    end
    opt Explicit research permission and material gap
        G->>R: Bounded public query
        R-->>G: Source evidence
    end
    G->>L: Budgeted request
    L->>M: Inference
    M-->>A: Response via routing and gateway
```

Generic existing-key clients are passed through unaugmented. Scoped sessions receive retrieval only within their approved scope. [Gateway contracts](docs/intelligence-gateway.md) · [Live research](docs/live-research.md)

## One project, one generation

```mermaid
flowchart TB
    O["Owner policy"] --> ID["Project ID + generation"]
    ID --> S["Scoped session credentials"]
    ID --> I["Knowledge namespace"]
    ID --> H["Private runtime / memory"]
    ID --> T["Event trail"]
    S --> N["nono + approved tools"]
    X["Explicit reset"] --> Y["New generation"]
    Y --> ID
```

The registration and approved source roots survive a reset; generation-scoped knowledge, runtime state and event history do not. Other projects and model files remain untouched. Backups and native KV erasure are separate concerns. [Isolation design](docs/project-isolation.md)

## Public interfaces

| Direction | Protocol | Typical default port |
| --- | --- | ---: |
| Client → Gateway | OpenAI-compatible HTTP | 4000 |
| Agent → Knowledge | Scoped REST via MCP adapter | 8001 |
| Routing → Inference | OpenAI-compatible HTTP | 8080 |
| Knowledge → Embeddings | Embedding API | 8081 |
| Core → Research | Optional broker API | 8002 |
| Operator → Prometheus / Grafana | Monitoring | 9090 / 3000 |

These are configurable defaults, not unrestricted published endpoints. Same-host private Compose routes and explicit private bind rules are derived from topology. Internal Qdrant and routing stay private unless expressly separated.

## Evidence drives the next iteration

```mermaid
flowchart LR
    G["Durable objective"] --> C["Criteria & milestones"]
    C --> A["Implementation"]
    A --> B["Command / browser evidence"]
    B --> V["Optional semantic review"]
    V -->|Defect or unknown| A
    V -->|Advisory support| F["Final regression"]
    F --> O["Owner review"]
```

A model finding is not functional verification. Checks use owner-enrolled inputs and bounded recipes in the existing sandbox. Positive semantic findings require a skeptical second inference; final review still belongs to the owner. Current images and text are transient reviewer inputs, not public search data. [Goal and check usage](docs/project-operations.md#goal-oriented-project-execution-opt-in) · [Vision](docs/vision.md)

## Implementation boundaries

- Single-tenant private deployments, not a public multi-tenant platform.
- Systemd user services and local Compose are owned per host; no SSH orchestrator.
- Optional [session memory](docs/session-memory.md) and [semantic navigation](docs/managed-intelligence-tools.md) are owner-managed and separately scoped.
- Scoped telemetry correlates observed spans; it is not full syscall or native backend tracing.
- Parallel scheduling and physical KV-cache isolation remain the backend's responsibilities and require real qualification.
- No automatically installed Strata weights or external/cloud evaluators; public research and package egress are explicit opt-ins.

[Project reference](docs/project-reference.md) · [Deployment reference](docs/deployment-reference.md) · [Implementation history](IMPLEMENTATION_PLAN.md)
