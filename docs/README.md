# Documentation

[← Modern Harness](../README.md)

A local-first system. One topology, ordinary project workflows, evidence that can be inspected.

## Choose your path

```mermaid
flowchart TD
    A["New installation"] --> S["Setup"]
    S --> D["Deployment"]
    D --> Q["Qualification"]
    Q --> P["Project operations"]
    P --> O["Telemetry / export"]
    P --> V["Goals / vision / tests"]
    P --> R["Optional research & knowledge"]
```

### Learn and operate

| Guide | What it covers |
| --- | --- |
| [Setup](setup.md) | From a trusted clone to the first project |
| [Deployment](deployment.md) | One or multiple hosts, credentials, update and migration |
| [CLI](cli.md) | Commands grouped by task and owner |
| [Project operations](project-operations.md) | Enroll, launch, attach, configure, stop, reset |
| [Qualification](qualification.md) | Real endpoint, sandbox, browser, broker and model checks |
| [Observability](observability.md) | Prometheus metrics, event chains, evidence export |
| [Vision & browser](vision.md) | Local multimodal model routing and screenshot review |
| [Architecture](../ARCHITECTURE.md) | Components, interfaces and trust boundaries |

### Feature guides

| Guide | Focus |
| --- | --- |
| [Knowledge](knowledge.md) · [Explorer](knowledge-explorer.md) | Index, retrieve and inspect evidence |
| [Knowledge lifecycle](knowledge-lifecycle.md) · [Live research](live-research.md) | Source management and public research |
| [Managed worker](worker-managed.md) · [Managed Intelligence tools](managed-intelligence-tools.md) | OpenCode, nono, Funes, Serena |
| [Session memory](session-memory.md) · [Project isolation](project-isolation.md) | Scoped state and permissions |
| [Long context](long-context.md) · [Strata concurrency](strata-concurrency.md) | Backend capacity diagnostics and limits |

### Detailed references and development

| Reference | Scope |
| --- | --- |
| [Deployment reference](deployment-reference.md) | Service inventory, DNS, binding, migration and preservation |
| [Project reference](project-reference.md) | Protocol limits, generation fencing, recipe and export contracts |
| [Intelligence Gateway](intelligence-gateway.md) | API and conditioning internals |
| [Consolidation](consolidation.md) · [Hardening](intelligence-hardening.md) | Index consistency, evidence and review |
| [Integration pilot](intelligence-pilot.md) · [Second increment](intelligence-next.md) | Historical development/qualification notes |
| [Intelligence roadmap](intelligence-roadmap.md) · [Implementation plan](../IMPLEMENTATION_PLAN.md) | Design milestones, remaining qualification |
| [Optional inference switching](../deployments/worker/llama-swap/README.md) | Exclusive alternative backend arrangement |

> Start with the operational guides. Technical references preserve detailed safety contracts and historical context; legacy `harness work` and global knowledge commands are not substitutes for the current project-scoped CLI.
