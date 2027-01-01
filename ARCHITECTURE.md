# Architecture

Modern Harness separates persistent AI infrastructure from compute-intensive execution. Clients use stable APIs regardless of the deployment topology.

![Modern Harness — clients, server and worker, with API, storage and monitoring flows](docs/architecture.svg)

## Responsibilities

| Server — persistent services | Worker — compute services |
| --- | --- |
| Intelligence Gateway: public API, scoped context; private LiteLLM: model aliases | Strata or placed OpenAI-compatible inference |
| FastAPI / MCP: knowledge access and memory tools | FastEmbed: embedding generation |
| Qdrant: hybrid vector index and source metadata | System and accelerator exporters |
| SQLite: notes, evidence-bound lessons, optional session outcomes | Backend-specific model files and runtime settings |
| Prometheus / Grafana: metrics and dashboards | Local indexing CLI / unified stdio Knowledge MCP |
| Optional Open WebUI and Phoenix | No required persistent application database |

The indexing CLI may run on any machine with access to the source files. It tracks file hashes and submits changed fragments to the server. The knowledge service requests embeddings from the worker and owns the index. Agents retrieve relevant fragments through MCP or REST; source files remain authoritative. A local stdio MCP process on the agent's machine exposes scoped repository indexing, retrieval, inventory and explicit notes using the same authenticated server REST API. It derives the Git root from its workspace; no remote filesystem access is needed.

## Interfaces

| Interface | Direction | Default port |
| --- | --- | ---: |
| OpenAI-compatible API | Client → gateway | 4000 |
| REST / streamable HTTP MCP | Client → knowledge service | 8001 |
| OpenAI-compatible inference | LiteLLM → placed inference | 8080 |
| OpenAI-compatible embeddings | Knowledge service / gateway → worker | 8081 |
| Prometheus metrics | Server → worker exporters | 9100 / 9835 |
| Dashboards | Browser → server | 3000 |
| Public research (optional) | Gateway / trusted host → separately placed broker → SearXNG/public HTTPS | 8002 |

## Transparent request enrichment

The [Intelligence Gateway](docs/intelligence-gateway.md) exposes the unchanged
local OpenAI-compatible URL. Managed workers can enroll their approved checkout
IDs using an independent host credential; the gateway then retrieves indexed
references automatically for eligible text turns, while generic existing-key
clients remain unaugmented. It never grants access from prompts/headers or
executes client tools. With explicit live research opt-in it plans public
queries using the trusted local model and requests evidence through the
separate [Research Broker](docs/live-research.md); the agent can request
live public evidence through its same scoped Gateway. Optional comparative
research uses the same local inference and shared broker budget; the host
proposes findings only after all referenced fragments are retained. The
existing learning/review store owns their lifecycle, including conflicts and
stale evidence. LiteLLM stays on
the private Compose network. See the
linked architecture and acceptance gates for the exact API surface and limits.

## Deployment

The canonical topology expands logical service placement into a validated
dependency graph, native systemd units and one or two host-local Compose
projects. See [deployment guide](docs/deployment.md). Inference is managed
Strata or an externally provided OpenAI-compatible endpoint; additional
aliases map to the selected backend, not implicit engine switching.
Private LAN routes replace container DNS only when services are separated.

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


## Reliable source visibility and local historical memory

Knowledge owns the SQLite visibility journal and Qdrant staged source
generations. All readers honor its committed visibility, including lesson
freshness. Managed OpenCode's owned debounce watcher triggers the same
reconciliation pathway as startup/query/exit, not a parallel index writer.

Optional Funes lives on the OpenCode worker, scoped to the approved checkout
selection. A pinned executable and prewarmed model cache are read-only;
maintenance runs in an offline nono child before/after sessions, and a
read-only MCP exposes local recall to the agent. The existing gateway remains
OpenAI-compatible and backend-independent; Funes is not a gateway service.
The server stores aggregate session observations only, not a Funes replica.
Curated conflict resolution remains an independent reviewer operation.
See [hardening](docs/intelligence-hardening.md) and [session memory](docs/session-memory.md).


### Optional native dependency reconciliation

The canonical topology accepts desired Funes and Serena declarations.
Deployment on the agent owner resolves verified native tool installations
into the existing narrow runtime contracts, commits a private per-host
receipt, and never modifies the shared TOML. Tool installation generations
are separate from services, checkout state and session transcripts.
No agent or ordinary daily service startup downloads packages or models.


## Planned first-class projects

The [project isolation target design](docs/project-isolation.md) now has a
first implementation: owner registry, UUID and generation fencing, a
separate service credential, Qdrant/SQLite namespace per generation,
scoped worker HOME/XDG/cache and LAN lifecycle, bounded event export and
offline capture/inference diagnostics. Legacy operator APIs remain separate.
See [project operations](docs/project-operations.md) for actual behavior and
limitations, including unresolved target-host qualification, legacy cleanup
and full event coverage. Native scheduling stays with the backend; see
[Strata serving concurrency](docs/strata-concurrency.md).

#### Goal-oriented project execution

An enrolled project may persist one active objective per generation in a
bounded Knowledge-side SQLite revision journal. The existing Intelligence
Gateway uses the same local inference route to draft and critique a structured
objective, and the existing discovery broker for a bounded public-gap research
round. It prioritizes the current goal packet over automatically retrieved
context. Scoped MCP tools record advisory milestone attempts via revision
compare-and-set; separate administrative operations attach host receipts and
owner decisions. No agent assertion is promoted to a trusted receipt. Reset
removes this state with the generation. The owner can also enroll bounded,
fixed command/JUnit or deterministic local HTML measurement recipes. The scoped
writer grant carries only recipe descriptors and digests, while the managed MCP
runs the resolved local recipes inside the existing sandbox. Revision-bound
reservations and unchanged input digests gate applicable milestone reports; all
recipes run at the final milestone. Check observations remain advisory, separate
from independent host receipts and owner acceptance. An optional semantic recipe
collects bounded owner-enrolled UTF-8 text or fresh local browser frames; a scoped
Gateway reviewer assesses exact required criterion IDs using the configured local
model (explicit allowed vision alias for images). A second skeptical inference is
necessary for positive semantic judgments. The Gateway authenticates the exact
revision-bound semantic reservation and receipt to Knowledge using a domain-separated
MAC under the existing service key; writer credentials alone cannot forge the
reviewer mutation. Evidence is transient and never enters public research or the
knowledge index. Closed-loop correction uses criterion-linked observations and
rejects stale/unchanged negative repeats, without promoting semantic support into
objective test evidence. Native inference scheduling
and actual model/visual quality remain distinct from workflow qualification.

#### Installation qualification and optional multimodal routing

The owner can create a scoped project qualification session without starting
an agent conversation. It traverses the same sandbox and credentials, verifies
real MCP/Knowledge observations and explicitly requested pinned broker
downloads, and checks session/trace/parent-span correlation. The deployment
doctor checks actual managed Prometheus scrape targets. An optional externally
managed private vision endpoint is represented by a separate local model alias
in the existing routing service, with its own routing-only credential. A
randomized image grounding diagnostic and existing actual screenshot semantic
recipes are separate: neither establishes domain expertise without real
artifact review. The harness does not install or manage that model.
