<div align="center">

<img src="docs/harness.svg" alt="Modern Harness — local AI infrastructure" width="900">

**One local AI platform. Any agent. Your models and your knowledge.**

[Quick install](#quick-install) · [Setup](#setup) · [Run](#run) · [Architecture](ARCHITECTURE.md) · [Roadmap](IMPLEMENTATION_PLAN.md)

</div>

## Architecture

```mermaid
flowchart LR
    A["OpenCode + MCP<br/>nono sandbox"] --> G[Intelligence Gateway]
    C[Other API clients] --> G
    A --> K[Knowledge]
    G --> R[LiteLLM]
    R --> I[Strata / OpenAI-compatible inference]
    G --> K
    K --> Q[Qdrant + local knowledge storage]
    K --> E[Embedding service]
    G -.-> W[Research broker / SearXNG]
    X[Knowledge Explorer] --> K
```

- **Gateway:** one OpenAI-compatible `/v1` API; optional scoped context enrichment.
- **Knowledge:** incremental code indexing, hybrid search, explicit memory, reviewed lessons and source inspection.
- **Agent:** OpenCode and local `harness_knowledge` MCP inside nono; optional `code_semantic_navigation` (Serena/clangd), `code_dependency_graph` (SCIP) and `session_memory` (Funes) MCPs.
- **Operations:** host-owned systemd services and Docker Compose; optional monitoring and web UIs. Existing external services can be reused.

## Quick install

On each managed host, from a trusted Harness checkout (Python 3.11+):

```bash
python3 -m venv ~/.local/share/modern-harness/venv
source ~/.local/share/modern-harness/venv/bin/activate
pip install '.[worker]'  # pip install . on Compose-only hosts
```

Required where selected: Docker Compose v2; Strata with an existing saved model profile; OpenCode V2 and nono on the agent host. On the agent host, install the [nono profile](docs/worker-managed.md#setup) once:

```bash
install -Dm600 deployments/worker/nono-harness-opencode.json ~/.config/nono/profiles/harness-opencode.json
```

Harness manages declared optional tools, embedding models and optional SearXNG/Research Broker containers, not the native prerequisites or Strata weights.

## Setup

One `~/.config/modern-harness/harness.toml` defines all hosts, services, placement, models and optional features. Choose:

| Setup | Configuration |
| --- | --- |
| All-in-one | [Single-host example](deployments/harness.single.example.toml) |
| Distributed / external services | [Multi-host example](deployments/harness.example.toml) |

Copy the chosen example for a new setup; configure DNS addresses and the inference profile; private bind overrides are optional. Use the same TOML on every host. For hosts requiring privileged Docker access, set `docker_sudo = true` in the corresponding host section; run Harness as your normal user ([Docker access](docs/deployment.md#docker-access-on-restricted-hosts)). Global OpenCode settings: `~/.config/modern-harness/opencode.json(c)`.

```bash
install -Dm600 deployments/harness.single.example.toml ~/.config/modern-harness/harness.toml
# Edit harness.toml before applying; select this machine's logical host ID.
harness deploy use-host local
harness deploy plan
harness key set api
harness key set gateway     # independent scoped-intelligence key
harness key set inference   # backend API key
harness deploy apply --install
harness deploy status
```

Reuse existing keys where available; in distributed setups, set keys on the required hosts and apply upstream hosts first. `--install` explicitly builds/pulls images, prepares embedding models and installs declared optional agent tools. Regular startup performs no such downloads. For existing installations, migrate rather than overwrite: [deployment, keys and migration](docs/deployment.md).

Enable features in the same TOML as needed:

- `[gateway] intelligence = true`: automatic repository context for enrolled agents.
- `[intelligence.lifecycle] enabled = true`: managed indexing, task context, verification and candidate lessons ([lifecycle](docs/knowledge-lifecycle.md)).
- Optional [Funes and Serena/clangd](docs/managed-intelligence-tools.md), [public research, opt-in HIGH-reasoning deep research and research-backed visual review](docs/live-research.md) and [monitoring / external services](docs/deployment.md).

## Run

From an approved project checkout on the agent host:

```bash
harness work .                            # Start local services and sandboxed OpenCode
harness work --workspace example          # Configured multi-repository workspace
harness work . --lan                      # Alternative: OpenCode app / LAN server
# In another terminal while the LAN server runs:
harness pair                              # Fresh pairing QR code
harness attach                            # Terminal UI for the running LAN session
```

Configure `[workspaces.*]` and `[agent.lan]` before using those options; see the [agent guide](docs/worker-managed.md). The regular entry point is `harness work .`; services on other hosts are managed locally on those hosts. Enabled indexing runs in an owned background process inside nono rather than blocking OpenCode readiness. Embedding preparation and serving share a persistent local model cache.

| Inspect / operate | Command or URL |
| --- | --- |
| Health | `harness status`, `harness doctor` |
| Sandbox and MCP | `harness agent . --check` |
| Logs | `harness logs knowledge` |
| Knowledge | `harness knowledge stats`, `harness knowledge repositories` |
| Background index progress | `harness index-status --workspace example --watch` |
| Models | `harness models` |
| Knowledge Explorer | Knowledge URL + `/explorer` |
| Client API | Gateway URL + `/v1` |
| Local service lifecycle | `harness up`, `harness down`, `harness start/stop/restart SERVICE` |
| Upgrade existing deployments | `harness deploy migration-plan`; [migration guide](docs/deployment.md#existing-installations-migration) |

Explicit deployment reports local service actions and replaces changed, Harness-owned native units; unchanged services are kept where possible. Stop/restart of a service with configured dependents requires `--allow-disruption`. External services are untouched.

## Status

In development; not production-ready. Deep-research and visual feedback contracts/benchmarks are implemented; real host/model/sandbox/browser acceptance and measured quality improvements remain open. See the [implementation plan](IMPLEMENTATION_PLAN.md) and [coding benchmarks](docs/intelligence-hardening.md). Single-tenant: use a trusted private network with firewall restrictions; do not expose the stack publicly.


## Isolated projects

The project CLI enrollment, scoped Knowledge/Gateway, generation reset/delete,
local lifecycle, continuous gateway event export, legacy admission freeze,
logical backup and offline restore rehearsal are available. Production restore
and physical legacy retirement still require qualification. It requires an independent project administrator key and
updated Knowledge/Gateway deployments. See [project operations](docs/project-operations.md)
for CLI, migration safeguards, browser/Strata diagnostics and remaining
target-host acceptance. Legacy data is not automatically imported or deleted.


## Long-context operation

Configure up to 1,048,576 tokens from the canonical topology with an explicit
served-profile ceiling, aligned agent/gateway limits and optional offline
digest-pinned tokenizer. See [Long-context operation](docs/long-context.md).
Configured capacity is not native model qualification.


For project capability policy, read-only project Knowledge Explorer access,
and exportable correlated research/Knowledge/tool events (including
`harness project telemetry NAME`), see
[Project-scoped operation](docs/project-operations.md).


Project owners can explicitly approve local development tool aliases and
download-only public npm/PyPI packages without granting registry egress to
the sandbox. See [project operations](docs/project-operations.md). Actual
target-host toolchain and broker acceptance remains required.

An opt-in persistent project [goal workflow](docs/project-operations.md#goal-oriented-project-execution-opt-in)
qualifies a vision and criteria with the local model, directs research to
material gaps, maintains bounded milestones across compaction and separates
reported progress from host evidence and owner acceptance. Optional owner-enrolled
command/JUnit and deterministic browser measurements gate applicable milestones
and the final regression pass. Failed or incomplete checks cannot advance those
milestones. Optional criterion-linked semantic review of enrolled text or actual
HTML captures uses a separate local reviewer and skeptical follow-up for
optimistic decisions. It returns concrete corrections or missing evidence, not
functional proof or owner acceptance. No benchmark mode, external model or
additional sandbox grant is required. Actual improvement of
generated artifacts must be measured on the target installation.

Use `harness project qualify NAME [--packages]` to exercise the actual scoped
worker, server, broker and observed event chains without an agent conversation.
`harness deploy doctor` also reports managed Prometheus scrape health.
An optional [independent local vision endpoint](docs/deployment.md#independent-local-vision-endpoint-optional)
and `harness inference vision-check --alias vision --idle-confirmed` allow
separate image-grounding qualification before semantic screenshot review.
See [practical qualification](docs/project-operations.md#practical-qualification-on-the-actual-installation);
the real deployment and semantic quality still need acceptance.
