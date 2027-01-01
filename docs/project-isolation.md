# Project-scoped Harness — target design

[Docs](README.md) · [Current operations](project-operations.md) · [Project reference](project-reference.md)

```mermaid
flowchart LR
    A["Project A · generation 1"] --> KA["Knowledge A1"]
    A --> MA["Memory / events A1"]
    B["Project B · generation 1"] --> KB["Knowledge B1"]
    B --> MB["Memory / events B1"]
    A -->|Explicit reset| C["Project A · generation 2"]
    C --> KC["Fresh scope A2"]
```

Project identity is separate from checkout identity. A reset is an explicit generation change; native inference cache isolation and host-specific acceptance still require separate evidence.

**Status: target design with first implementation.** See [project operations](project-operations.md) for the implemented commands, explicit constraints and outstanding host acceptance. Legacy operator APIs remain isolated from the new generation namespaces.
A normal project is the unit of work, not a special benchmark mode. The same
tools must work for a small standalone HTML task and a multi-repository
software project.

## Boundaries and identity

- The deployment remains the owner of host placement, installed tools, model
  files, routing, service credentials and the nono base security profile.
  A project is an explicit, owner-registered logical identity with an opaque
  UUID, name, generation, immutable launch-time configuration revision and
  approved resources. A project may refer to a plain directory and/or approved
  Git checkouts; a Git root is a source resource, not project identity.
  Do not auto-register a checkout or silently initialize a Git repository.
- Paths are canonical and validated on the owning host. Writable resource
  claims must not overlap between active projects. Read-only resources and
  shared knowledge require separate explicit grants, recorded in the project
  configuration. Moving/renaming a project changes its authorized resource
  mapping, not its UUID. Recreating the name after deletion creates a new UUID.
- Project generation changes on reset. Each active session gets a new session
  ID and a revocable scoped credential. Project/generation/session scope is
  resolved by a trusted owner and service, never from an agent-controlled
  header, prompt, file path, environment override or MCP argument. A service
  validates the effective grant, including the generation, on every operation.
  The boundary is between projects in an operator-owned private deployment;
  this is not a claim of multi-tenant isolation against a compromised host
  administrator or backend. Preserve independent review/admin credentials.
- No implicit access to other projects, even if they have the same model,
  resource content, name, public URL or checkout history. Explicitly imported
  sources/lessons must retain provenance, freshness and approval state and
  may be revoked. A project must be able to start empty without destroying
  another project's data. Shared immutable tool binaries, browser installation,
  model weights and embedding model cache are allowed; task-derived results
  and caches are not shared by default.

## Operator CLI and state machine

Implemented CLI and target workflow (see operations for limitations):

```sh
harness deploy apply                         # infrastructure, as today
harness project create example --root ./example
harness project start example --lan          # or no --lan for a local TUI
harness project list
harness project status example
harness project attach example
harness project pair example
harness project logs example --follow
harness project logs example --component research --errors
harness project export example --session SESSION --format jsonl --out events.jsonl
harness project stop example
harness project reset example --plan
harness project reset example --confirm
harness project delete example --plan
harness project delete example --confirm
```

Omit the name only from start/status/attach when the current directory maps
unambiguously to an enrolled project; otherwise fail with a selection error.
The explicit project name is required for destructive operations. Create/edit
validate roots, checkout resources, model alias and context limits, component
enablement, disclosure, review recipe, LAN policy and retention in one canonical
project record referenced from the existing trusted topology. The owner sees
the resolved effective configuration. Disabling a capability never broadens
permissions. A project may be reconfigured while stopped; running sessions
retain their approved revision. Keep the existing work/agent/workspace and
attach/pair entry points as documented compatibility adapters using the same
mechanism; do not maintain two independent lifecycle implementations.
Compatibility on legacy deployments must not silently convert old data into
project-scoped knowledge.

States: registered/stopped, starting, running, stopping, failed, resetting,
deleting. Persist owner-only identity/revision, per-session event outcomes and
process/lease receipts; use atomic transitions, scoped locks and crash
reconciliation. Start validates all grants, ensures declared infrastructure is
available, creates session-scoped configuration, registers the scoped bearer
and only then starts OpenCode. No starting or stopping shared inference on
individual project reset/stop. Stop drains only the selected project's owned
processes and cancels outstanding requests, tools, browser children and LAN
listeners before revoking the session. Expose ambiguous/failed cleanup rather
than reporting a successful stop/reset. A foreign process or occupied port is
never killed or adopted implicitly.

## Scope of every component

| Component | Separation and shared service responsibilities |
| --- | --- |
| OpenCode | Generate provider/MCP configuration per session; project-specific data, cache, state, temp and generated config roots, including side sessions and scratch artifacts. A read-only global base may supply presentation defaults, not grants; no access to another project's raw history. |
| nono | Reuse the hardened base profile; derive grants from validated resources and immutable capability policy (not the model). Preserve network/IPC denial, private project/child process state, canaries and credential exclusion. |
| LAN / attach | Per-project owned listeners, atomic port allocation within an approved private range or explicit port, independent one-time QR/credentials and session records; project-selecting attach/pair/check; preserve same-server guarantees and reject replay, cross-project and stale state. |
| Knowledge / Qdrant | Server-enforced project and generation scope for every read/write/inventory/search/sync/delete, source visibility journal and graph. Use shared physical services with scoped collections/filters and indexes where appropriate, not a container stack per project. Source IDs inside a scope still identify exact resources/snapshots. Code, notes, lessons, approved findings, candidates, outcomes, index manifests and imported public documents must all be scoped. The existing installation/path identity and shared public-research UUID cannot provide this authorization alone. |
| Funes | Scoped store, extracted turns, receipts, locks and maintenance; no global OpenCode DB fallback in project mode. Disabling memory removes capture/recall, not project isolation. |
| Gateway and research | Bind registration/caches/references, budgets, evidence, retained documents and reports to project/generation/session; no unrestricted shared knowledge key in the agent. Research broker stays private and only receives policy-approved public queries. The broker and SearXNG are shared infrastructure, but retained search results, project-specific query state and artifacts are separate. Shared broker cache/engine telemetry is not trusted project evidence. Strict disclosure and retention permissions remain. |
| Other MCPs / tools | One project capability contract for graph/Serena, external tools, file access, and verification. Enroll fixed recipes and endpoints on the host. A tool without verifiable scope is unavailable by default, not given fallback global access. |
| Browser / visual review | Install a qualified Chromium/Playwright once on the worker; isolated profile/cache/temp and project resource snapshot per invocation. No direct Internet, private host IPC, credential access, or unrestricted file reads. Keep Chromium sandbox enabled; qualify nested nono/WebGL, otherwise use an independently confined renderer with narrow fixed capture protocol. Bound files, outputs, time and child-process cleanup. |
| Inference | Retain Strata/native scheduler and LiteLLM routing. Map trusted requests to project/session/trace; verify version-specific cache/session capabilities. No automatic replay of other projects' prompts or retained state. Immutable weights and safe identical-prefix optimizations may be shared only where verified not to expose history. A backend without targeted cache invalidation cannot claim physical per-project cache erasure; report that limitation, or require separately approved exclusive maintenance when hard erasure is required. |
| Observability | Scoped event store/export plus shared operational metrics; no high-cardinality project/trace IDs as Prometheus labels. Unattributable shared service events remain global, not assigned by timestamp. |

For a shared checkout, index a project-owned namespace from its approved
resources, or explicitly grant read-only access to a separately maintained
snapshot. No duplicate indexing of a logical project by competing writers.
Global service health metrics and operator diagnostics remain separate from
the per-project knowledge and event store. Different trust domains still
require distinct secured deployments.

## Migration, backup and reset

The initial project-aware release is a **cold knowledge migration**, not an
automatic import of legacy data. Before switching, stop affected sessions,
watchers and writers; inventory and back up the existing Qdrant collections,
SQLite databases/journal, local identity/index manifests, graph data, scoped
Funes/OpenCode state, task/cache/capture directories and diagnostic outcomes.
Verify the coordinated backup can be restored. Keep deployment configuration,
source repositories, installed tools, weights, credentials and model caches.
Do not use a blanket Compose volume wipe. Legacy knowledge becomes
inaccessible to new project scopes, and after explicit owner acceptance is
removed from active storage; the backup is separate and never readable by
ordinary project tools. A missing/incomplete migration must block the new
scope rather than read legacy data. No erasure of unrelated operator files.
Any optional legacy import is a separate explicit reviewed operation, not
part of the cold migration.

Reset is a host-authorized, scoped, resumable operation with inventory/plan,
confirmation and no active session. It revokes outstanding credentials and
leases, rolls generation, removes project-owned indexed code copies, notes,
lessons/candidates, retained public documents, references, graphs, manifests,
Funes/turns, OpenCode conversations/cache/temp artifacts, capture state,
outcomes and event history, including references in auxiliary indexes. It
preserves the registration, approved settings and all source files. A clean
index may be rebuilt from those files; it must not reload the old generation.
Export diagnostic evidence before reset if desired. Archived/exported data is
not active knowledge and is never imported automatically.

Delete additionally removes the project registration after scoped cleanup.
Neither command deletes project source trees, model files or another project's
state, including shared explicit grants. Backend KV invalidation and physical
storage erasure need capability-specific receipts, with unresolved external,
backup or process-owned data explicitly reported. Reset remains incomplete
until the active namespace is inaccessible and required owned cleanup has
been verified; retry is idempotent and old/stale writers cannot resurrect it.

## Observability and portable exports

Reuse existing GatewayAudit, lifecycle outcomes, Prometheus/Grafana and
Explorer. Add a versioned structured event contract and a bounded durable,
project-scoped event store with authenticated host/service writes, local
spooling/retry if disconnected, retention/rotation and explicit lost-event
counts. Prefer standard OpenTelemetry trace/span identity and JSONL export;
no mandatory additional monitoring service. An event contains timestamp,
origin sequence, project UUID/generation, session, turn/request linkage,
trace/span/parent, component, stage, outcome, duration, bounded typed metadata
and evidence references. Use monotonic timings for durations and preserve
per-producer event order; clock synchronization is helpful but time alone never
establishes causality. Record schema version and unknown/unsupported fields.
Backend request correlation is native/verified or marked unavailable.

Instrument registration, launch/stop, nono denial, retrieval query decisions
(including abstention and actual injected evidence IDs), session recall,
research plan/search/fetch/critique/synthesis, browser capture/visual review,
tool execution, model waiting/inference, response usage and verification.
Record model/engine/config/version and source/capture/input digests.
Technical transport success is not task correctness, and a reference injected
is not proof it influenced the answer. Where a backend exposes no queue or
per-request cache metric, record null, not an estimate presented as fact.
A research failure, skipped verification or truncated event stream remains
visible. Never derive private inference thoughts from counts.

Do not collect raw prompts, assistant reasoning, arbitrary command/env text,
API keys, private paths in exported metadata or unrestricted webpage content
by default. Use allowlisted typed attributes and sanitized reason codes;
explicit opt-in is required for bounded content/artifacts with local retention,
redaction and owner review before export. An untrusted tool/model cannot
write an authoritative success event. Existing service logs may be linked to
a trace only when correlation is established.

Export a bounded, owner-only snapshot by project/generation, optional session,
time range or component. Use stable ordered JSONL for events, JSON manifest
with schema versions, counts/digests, correlation coverage, model/profile and
component versions (no secrets), metrics summaries, sanitized research and
verification reports; optional approved screenshots/artifacts, summary.md,
and checksum manifest. Include gaps, unavailable data, truncation and
unattributed global events only in a clearly separate optional section.
Export has no effect on a running project, does not call any external service,
does not automatically include full database/log dumps, and is never fed
back into active memory. Archive paths and filenames are validated against
traversal/symlinks. Test round-trip parsing, integrity, authorization,
redaction, incomplete export reporting and reset-after-export.

## Quality gates, not just more context

The project isolation solves contamination and task scope but does not by
itself improve the scene. The observed task returned unrelated source
fragments, irrelevant historical memories and incomplete public research.
Address the actual pipeline:

1. Task-aware retrieval with relevance gating/abstention, tests on unrelated
   tasks and relevant code/anatomy/reference queries. Use calibrated ranking
   and measured context contribution rather than always reserving arbitrary
   quota per repository. Treat recalled conversation as unreviewed evidence.
2. Correct context accounting: distinguish bytes/body safety caps from model
   context tokens and output reserve; use qualified backend tokenizer/chat
   template or clearly bounded estimates, record skip reasons; the existing
   conservative byte guard can suppress enrichment during ordinary long
   coding sessions. Keep private inputs local. No claim of million-token
   capability from merely raising a limit.
3. Research quality: explicit task requirements, relevant authoritative
   findings with provenance, evidence gaps, bounded repair/followups and
   honest incomplete results; prevent unrelated snippets from displacing
   better evidence. Optional cross-session reuse only within that project.
4. Generic offline browser qualification, console/resource and WebGL checks,
   deterministic timeline sampling across the whole animation (not only the
   current three samples up to ten seconds), and repeatable screenshot
   hashes or documented nondeterminism. For animation, validate actual
   functional invariants (e.g. contacts, loop continuity, collisions) with
   independent tests; screenshots alone do not prove motion. Qualify local
   vision route and source/reference comparison separately; review and
   recapture after edits. Preserve local-only project artifact access.
5. The same ordinary project create/start/export/reset workflow must work for
   code and creative artifacts. No special benchmark project mode. Use
   independent fresh projects with identical approved inputs/model/time
   budget when comparing capabilities, and evaluate actual outputs against
   agreed requirements, not only the number of research calls.

## Implementation and acceptance sequence

- P1 Registry/identity/CLI contract: project resource validation, immutable
  launch revision, generations, project selection and compatibility adapters.
  Specify scope on every client/server operation before changing storage.
- P2 Storage and authorization: scope all rows/indexes and broker retention,
  scoped credential routing and legacy denial, scoped read-only import;
  coordinated backup, cold migration and generation-fenced reset/delete
  (test crash/resume, stale writers and absence of cross-project reads).
- P3 Worker and LAN: project-specific OpenCode/XDG/temp/Funes/browser/tool
  roots, per-project locks, writer ownership, independent LAN/IPC/attach/pair
  and safe process cleanup. Keep model-exclusive maintenance separate from
  ordinary project runs. Test two distinct projects concurrently and refusal
  for overlapping writable roots/ports or foreign resources.
- P4 Correlated events and export: scoped producers and durable retention,
  sanitized fields, causality, diagnostics and portable export integrated
  with existing Explorer/metrics; no new unconditional content collection.
- P5 Research and context quality: relevance/abstention and token budgeting,
  provenance, domain gaps and outcome reports; deterministic negative
  controls for irrelevant memory/indexed and failed research.
- P6 Browser/visual qualification: managed offline browser and sandbox smoke,
  full-duration deterministic captures, console/WebGL, independent functional
  gates and local vision qualification. No nono or Chromium sandbox weakening.
- P7 Integrated migration/acceptance: verify backup and reset, actual server/
  worker deployment, fresh-project end-to-end including two simultaneous
  OpenCode instances with Android/attach, isolated events and exports,
  actual Strata scheduling (see [concurrency check](strata-concurrency.md)),
  public research and visual quality. Keep failures and unavailable signals.
  No declaration of target success before real deployment testing.
- P8 Optional long-context backend evaluation is independent: KVMem/PolyStrata
  and alternative OpenAI-compatible routes may be qualified for correctness,
  resource use, cancellation, model-native/logical context and KV isolation.
  Do not change the default backend, use a second scheduler or advertise
  expanded limits before qualification.

Sequence the scope/authorization and migration foundation before enabling
parallel projects. Existing tests and public deployment contracts must remain
green at each increment. Avoid a flag-only project namespace that leaves old
tools or shared credential endpoints able to bypass it. The current implementation
uses an independent project administration key and one collection/SQLite namespace
per project generation. Durable legacy admission fencing, logical backup/restore rehearsal and continuous
owner-side gateway event delivery are implemented. Physical legacy retirement,
production restore qualification, service-side durable event journaling,
exclusive learning coordination, project Explorer and host acceptance remain
pending. Actual Strata scheduling and physical KV isolation qualification are
explicitly postponed by the owner; they are not prerequisites for continuing
the remaining project infrastructure work.
