# Implementation plan

[Home](README.md) · [Documentation](docs/README.md) · [Practical qualification](docs/qualification.md)

## Reading the status

| Area | Implemented mechanisms | Remaining practical evidence |
| --- | --- | --- |
| Deployment | Owner-local topology reconciliation | Actual service and network qualification |
| Projects | Generation scope, capabilities, logs and reset | Real sandbox, broker and LAN operation |
| Intelligence | Knowledge, optional research and goal criteria | Measured task quality |
| Review | Command and browser recipes, local multimodal route | Native rendering and image grounding on the target installation |
| Inference | Routing and capacity diagnostics | Native maximum context, queue behaviour and KV isolation |

The original milestones below retain development history; checked implementation items are not a claim that every target-host acceptance gate has passed.

## L1 — Infrastructure
- [x] Server Compose, standalone/distributed setup, persistent state, CLI and CI.
- [x] Hardware-neutral step-by-step installation and troubleshooting.
- [ ] Lock dependencies and pin compatible image digests; add tested backup/restore procedure.

## L2 — Inference and lifecycle
- [x] Delegate exclusive backend lifecycle to llama-swap (no custom model manager).
- [x] Dense/fast gateway aliases, single-engine alternative, worker config and optional systemd unit.
- [x] Model listing and streaming/tool-call benchmark CLI; mock protocol tests.
- [ ] Validate installed llama-swap/llama.cpp/Strata versions, switch in both directions, confirm no orphan processes, idle TTL and cold-start behavior.
- [ ] Full Compose smoke test with real backends and current OpenCode versions; record tool-calling and generation results.
- [ ] Optional host wake-on-LAN only if justified; not part of model lifecycle.

## L3 — Observability
- [x] Prometheus/Grafana baseline and knowledge counters.
- [x] Route inference scrape to the stable proxy, not a model-waking upstream URL.
- [x] Backend-independent operations dashboard, authenticated proxy scrape and optional direct-backend panels.
- [ ] Validate metric names against the installed versions; optionally collect direct backend metrics without triggering loads.
- [ ] OpenTelemetry/Phoenix instrumentation with explicit content-capture opt-in.

## L4 — Knowledge
- [x] Hybrid dense/BM25 retrieval, lexical symbols, syntax-aware chunks, incremental indexing and model-versioned collections.
- [x] Prior retrieval, syntax and REST tests passed in CI at a3581e7.
- [x] Local worker MCP incremental repository indexing using the shared CLI manifest and serialized local sync.
- [x] Per-installation checkout identities and scoped retrieval (legacy preserved).
- [ ] Automatic change tracking.
- [ ] Crash-safe source replacement, writer coordination and index recovery.
- [ ] Real embedding and repository retrieval evaluation, token-aware chunking, optional semantic symbol resolution.

## L5 — Tools and memory
- [x] Authenticated REST and MCP tools; explicit SQLite memory.
- [x] Local worker MCP write tool for explicitly approved project notes.
- [ ] Live OpenCode V2 acceptance for the unified local Knowledge MCP.
- [ ] MCP network/auth acceptance and optional scoped authorization; document single-tenant boundary.
- [ ] Backup/restore and memory lifecycle checks.

## L6 — Integration and release
- [x] Versioned client configuration and setup guide.
- [ ] Validate new CI tests and full real deployment; benchmark task success/time to successful build, not only tokens per second.
- [ ] Record compatible version matrix, security review and release checklist.

Checked items denote implemented repository work unless an explicit validation result is stated. Real engine and hardware tests are not implied.


## W — All-in-one worker and Knowledge Explorer

- [x] W1: validated worker TOML, direct Strata profile, optional trusted V2 agent configuration.
- [x] W2: systemd user service plan, readiness checks, rollback, managed stop/status/logs.
- [x] W3: unified local `harness_knowledge` MCP with eleven named tools; scope IDs, authenticated REST inventory and notes, legacy preservation.
- [x] W4: hardened nono launcher, generated provider configuration, standalone agent and Unix IPC canary; no unsandboxed fallback.
- [x] W5: diagnostic commands for real models, embeddings and sandboxed stdio MCP; local synthetic regression coverage.
- [ ] W6: real worker/NAS hardware, systemd, Strata, exporter and nono/OpenCode acceptance, including actual tool calling and effective sandbox grants.
- [x] Knowledge Explorer: stored-source inventory, scoped search/inspection, provenance, notes and explicit removals, CLI parity.
- [ ] Scale inventory with a durable source catalogue; backup/restore and operator deployment acceptance.
- [ ] Autonomous external research/ingestion and source evaluation (separate milestone).

## W7 — OpenCode-specific LAN frontend

- [x] W7.1: dedicated foreground OpenCode server under the existing hardened nono profile.
- [x] W7.2: opt-in private IP/hostname bind (single validated address, pinned QR) and source subnet filter, bounded connect-only Unix bridge; optional TLS.
- [x] W7.3: per-instance authenticated native pairing, automatic QR and `harness pair`; no shared background service.
- [x] W7.4: native terminal attachment to the same LAN server/session, isolated client-only nono with blocked external networking, no gateway credential; no unsandboxed fallback.
- [x] W7.5 implementation: lifecycle ownership and signal cleanup, atomic session state, stale-session rejection, active-stream regression, live native pairing/token/replay diagnostic and hardware acceptance instructions.
- [ ] W7.5 release gate: run the documented [actual worker and mobile acceptance](docs/worker-managed.md#w75-acceptance-actual-worker-and-device). Synthetic tests do not prove the real nono/OpenCode/app integration.

## K — Code intelligence and autonomous knowledge

Design and research: [Intelligence roadmap](docs/intelligence-roadmap.md).
Implemented pilot and remaining release gates: [Intelligence pilot](docs/intelligence-pilot.md), [second integration increment](docs/intelligence-next.md), [managed knowledge lifecycle](docs/knowledge-lifecycle.md).

- [x] Named multi-checkout workspaces, individual nono grants, global OpenCode base and workspace-scoped MCP tools (real sandbox acceptance pending).
- [ ] K1: opt-in filtered Serena stdio integration, entrypoint pin checks and tool health implemented; explicit versioned upstream installation and hashed lock implemented; real C++/nono acceptance pending.
- [ ] K2: scoped SCIP import, local graph MCP and stale snapshot refusal implemented; optional pinned offline generation on session start/end implemented; real compiler output and CGC/CBM comparison pending.
- [ ] K3: opt-in startup sync, unchanged-file parse avoidance and bounded task context and retrieval benchmark implemented; query-triggered coalesced refresh and SCIP invalidation implemented; consolidated task retrieval and final session refresh implemented; file watcher and real benchmark runs pending.
- [ ] K4: isolated public research broker, public-address/redirect validation, explicit provenance ingestion and imported-source MCP search implemented; fixed operator-source/topic refresh and agent topic-ID queue implemented; real broker/SearXNG deployment and document conversion pending.
- [ ] K5: scoped candidate evidence, manual review, persisted-snapshot invalidation, CLI and Explorer implemented; explicit local model extraction and independent review token implemented; changed/checkpointed-source session-end extraction and exact active-candidate de-duplication implemented; validated test evidence linkage and real model acceptance pending.
- [ ] K6: gold-location retrieval benchmark and explicit offline nono build/test verification with fresh JUnit, input fingerprints and private reports implemented; automatic enrolled primary/changed-owner gates and per-stage lifecycle reports implemented; controlled repeated model runs, validated lesson linkage, visual feedback and target-worker verification pending.
- [ ] K7: opt-in worker configuration, pin validation, status/agent --check and pilot instructions implemented; versioned installer and rollback/backup instructions implemented; one-command opt-in lifecycle, diagnostic status and session lock implemented; real upgrade and hardware gates pending.


## A — Client-independent Intelligence Gateway

Implementation and activation: [Intelligence Gateway](docs/intelligence-gateway.md).
This is a generic API layer, not an OpenCode-only task orchestrator.

- [x] A1 implementation: fixed local API front of LiteLLM on existing port 4000, bounded request surface, authenticated forwarding, SSE/HTTP error preservation and cancellation; real loopback provider-fixture transport test.
- [x] A2 implementation: independent host registration credential, scoped short-lived bearer from approved checkout identities and local model; deterministic request eligibility and private query shaping.
- [x] A3 implementation: one query embedding across approved ranks, optional reviewed/public references, bounded injection/relative provenance, fail-open with explicit outcome, exact-prefix tool-loop cache.
- [ ] A1–A3 target release gate: actual NAS Compose, Strata and OpenCode (including live tool calls and effective nono credential denial); model context/latency and retrieval quality.
- [ ] A4: imported public retrieval and optional curated phrase/gap matching, bounded topic-ID handoff into existing host research lifecycle implemented; richer gap analysis and real broker/egress acceptance pending.
- [ ] A5: context and transport counters implemented; trustworthy agent task/verification events and structured result analysis pending.
- [ ] A6: reuse existing changed/evidence-bound pending learning, not completion-based auto approval; link reviewed lessons to verified outcomes and reuse evidence.
- [ ] A7: scoped reference report/gateway-check, Prometheus and Grafana dashboard implemented; repeated comparative real task benchmarks, historical Explorer quality metrics and release review pending.

## D — Canonical distributed deployment

- D1 inventory: logical service registry, stable owners and dependency graph.
- D2 canonical configuration: one strict TOML, host placement, derived URLs,
  explicit private network acknowledgement and separate credential files.
- D3 local planner/lifecycle: plan/render/apply/status/doctor/logs/down; native
  systemd and generated Compose; explicit installation, local ownership manifest.
- D4 migration: non-overwriting legacy worker import and selected literal
  credential import; stable container/project/volume identities, existing
  data volume requirement by default; no automatic data movement.
- D5 remove active legacy Compose/.env templates and redundant setup scripts;
  retain legacy input parser only for migration. Guide and examples in docs/deployment.md.
- D6 configuration/security/migration/lifecycle tests and generated Compose CI.
  Actual Docker/Strata/nono/LAN acceptance remains a target-host gate.

## E — Consolidation and completion of existing K/A capabilities

- E1 repair-aware incremental synchronization and authoritative scoped catalogue;
  startup/query/end refresh. Transactional crash isolation and watcher are implemented in I1.
- E2/E3 shared batched hybrid retrieval, explicit lexical lane, relevant historical
  reviewed lessons, optional current SCIP candidate hints and Serena guidance;
  local execution boundary preserved. Real producer/model acceptance pending.
- E4/E5 host-observed outcome links existing candidate IDs, injected references
  and actual unchanged-snapshot verification results; opt-in independent-key
  publication and bounded retry. No automatic approval or task-success inference.
- E6 freshness denial and recovery retain historical observations; no arbitrary
  public egress or autonomous weight training.
- E7 exact-answer same-model paired benchmark, privacy-preserving saved reports;
  controlled coding/build-success comparison implemented in I3; real user gold runs pending.
- E8 Explorer and CLI session history, scoped counts and linked lesson inspection.
  See [consolidation](docs/consolidation.md) for activation and limits.
- D7 and real K/A release gates still require target-host acceptance.

## F — Dynamic live research

- F1: explicit deployment and scoped-session opt-in; trusted local query planner,
  minimization, deny checks and independent broker credential implemented.
  Free-form model queries cannot guarantee DLP; strict local mode remains default.
- F2: same-turn bounded public retrieval and provenance injection, cancellation,
  fail-open behavior and turn reuse; source/URL/byte safety remains broker-owned.
- F3: on-demand live research through existing sandboxed Knowledge MCP, shared
  attempt budget; no additional external agent grants or direct broker access.
- F4: host-owned optional retention with source permission, compact source and
  outcome observability in existing CLI, Explorer and Prometheus.
- F5: single TOML activation, probe and deterministic integration/negative tests.
  Actual SearXNG/Strata/nono latency and quality gates remain open. No unrestricted
  confidential-data egress, browser/PDF crawling, or automatically approved claims.

See [live research](docs/live-research.md).


## G — Autonomous public knowledge deepening

- G1: typed public source comparison with exact indexed fragment identities;
  supporting and contradicting evidence separate from model judgments.
- G2: at most one follow-up query within the existing shared search/time budget;
  same broker boundary, local model, and scoped MCP/inference entry points.
- G3: retain findings only when all referenced documents are permitted and
  imported; reuse the candidate/review/staleness lifecycle. Conflict blocks
  approval; no automatically trusted knowledge.
- G4: approved public findings reusable across projects only with learning
  and public scope enabled; Explorer evidence and session candidate links.
- G5: deterministic integration and negative tests; real Strata/SearXNG/nono
  quality and latency remain deployment acceptance gates.

See [comparative research](docs/live-research.md#g--comparative-research-and-reusable-public-knowledge).

### G6–G13 — task-driven deep research

- G6: opt-in deep workflow requests HIGH reasoning on each internal model call;
  operator-qualified aliases, independent output/model-call budgets, no silent
  downgrade. Actual LiteLLM/Strata reasoning capability remains a target gate.
- G7: typed dynamic multi-domain plan for fresh user tasks, using scoped public
  evidence and existing retrieval; no fixed domain list.
- G8: breadth-first source collection with origin diversity, exact chunks,
  bounded round-robin follow-ups and shared session budgets.
- G9: separate analyst and critical reviewer contexts, source-ID resolution,
  contradiction/support handling, and conservative corroboration gate.
- G10: explicit reviewed/incomplete domain coverage, cross-domain synthesis
  gate, partial output on provider failure or budget exhaustion.
- G11: per-domain public indexed retrieval before web discovery, exact reused
  source identities, revalidation at candidate persistence, evidence-linked
  synthesis and opt-in durable advisory research reports in the existing
  outcome store/Explorer. No automatic promotion to approved knowledge.
- G12: opt-in bounded PDF extraction and vision-reference ingestion, local
  fresh artifact capture via an operator-enrolled worker recipe (standalone
  HTML adapter or generic renderer), two-stage visual feedback, scoped
  follow-up reference queries, bounded review rounds, final enrolled-input
  hash gate and audit/Explorer. Model comparisons remain advisory, separate
  from build/JUnit; OCR/video are outside this increment.
- G13: paired real-route benchmark on three public domains, a synthetic
  LOW/HIGH and vision qualification probe, reported token usage/latency,
  explicit operator rubric score reduction with no omission of failed pairs.
  Real target acceptance remains open: verify backend HIGH semantics, search
  and vision support, run and score paired tasks, validate nono/browser/agent
  end-to-end, measure latency/resources and OpenCode timeouts.
  Deterministic contract tests do not establish factual quality or real model
  performance.

- G6–G13 robustness follow-up: explicit response schemas and dynamic limits,
  one shared-budget output repair, partial-plan/topic failure isolation,
  sanitized stage and schema diagnostics, and independent public research on
  failed local retrieval. Deterministic regressions cover oversized questions,
  persistent invalid rows, failure isolation, budget and disclosure checks.
  Real target acceptance and source quality measurement remain open.
- Shared scoped pre-header budget across managed OpenCode (terminal/LAN),
  gateway, live check and paired benchmark; ordinary sessions and streaming
  bodies keep their existing timeout behavior. Permission, deadline and
  delayed-stream regressions; real worker/mobile/proxy acceptance remains open.

See [deep research](docs/live-research.md#deep-research-g6g13).



## I — Reliability and observed quality

- I1: owned filesystem watcher, durable per-source visibility journal and
  crash/recovery tests. One owning Knowledge process; coordinated storage backup.
- I2: evidence quality summary and independent conflict correction preserving
  the original evidence, atomic rejection/revision and separate approval.
- I3: same-model, paired controlled coding benchmark with disposable fixtures,
  actual build/JUnit gates, frozen input digests and private saved reports.
  Target-host runs and demonstrated improvements remain open.

See [reliability and measured coding](docs/intelligence-hardening.md).

## H — Optional Funes session memory

- H1: explicit operator-pinned local release installation and optional model prewarm.
- H2: isolated managed OpenCode V2 session store, bounded append-only extraction,
  checksum receipts and nono-offline maintenance at managed session boundaries.
- H3: restricted local `session_memory` MCP and sibling scope denial canary.
- H4: single TOML opt-in, existing lifecycle/history and Explorer aggregate status.
- H5: bounded recall in task context and independent gold recall benchmark.
  Real binary/schema/model, nono and two-session target-host acceptance are open;
  no upstream cloud hooks, global-history import or automatic knowledge approval.

See [Funes session memory](docs/session-memory.md).


## H6 / D8 — Declarative Intelligence dependency installation

- Canonical desired tool versions; owner-agent-only explicit installation
  via deploy apply --install; no network install during normal work.
- Upstream verified Funes artifact and synthetic model prewarm, pinned uv
  bootstrap and hash-locked Serena package environment. Existing host
  clangd or verified standalone archive, no sudo or system OS changes.
- Atomic, private host-local runtime receipts, integrity checking, idempotent
  reapply, safe failed upgrades and create-only optional project preparation.
- Real release/model downloads, real compiler navigation and
  nono integration remain target-worker acceptance gates.

See [managed Intelligence tools](docs/managed-intelligence-tools.md).

## D9 — Local lifecycle and explicit legacy adoption

- Managed/external/omitted monitoring configuration remains one topology;
  tests cover all three Grafana modes.
- Local manifest-scoped start/stop/restart with dependent-service acknowledgement,
  local dependency checks, no cascading changes, rebuilds or downloads.
- Local migration inventory, explicit adoption of matching legacy Compose
  mounts/native fingerprints, selected legacy retirement without deletion;
  unknown listeners are operator-owned. No remote takeover or forced shutdown.
- Deterministic unit tests; real Compose/systemd adoption, shutdown and
  restart on deployment hosts remain acceptance gates.

## D10 — DNS-first private listeners

- Portable host addresses with optional DNS/literal bind overrides; offline
  topology planning and migration without mandatory IP arguments.
- Owner-side unique private IPv4 resolution, local interface validation, pinned
  native/Docker listener addresses and native health probes.
- Persisted bind snapshots; explicit reapply on DNS drift, independent
  shutdown, unchanged LAN subnet and firewall policies.
- Deterministic DNS/ownership/drift tests; real target-host acceptance remains open.

## D11 — Explicit deployment reconciliation

- Preflight every selected native unit; replace changed Harness-owned services
  on explicit apply, keep unchanged ones, refuse unknown ownership. Legacy
  adoption still requires explicit approval; daily work does not replace units.
- Use saved Strata profile revisions in the native fingerprint. Complete
  installation and validation before stopping changed services.
- Report planned local actions and observed native/Compose results; reuse
  identical generated Compose files to avoid unnecessary recreation. Preserve
  external services, unplaced services, models, keys and persistent volumes.
- Deterministic transition/ownership tests; target systemd/Compose acceptance open.

## D12 — Host-specific Docker authorization

- Opt-in `hosts.NAME.docker_sudo`; shared local Docker/Compose execution path,
  terminal authentication or noninteractive refusal, restricted credential
  environment forwarding without exposing values in argv.
- Keep ordinary-user Harness state, native service execution and socket
  selection; no changes to socket permissions, sudoers or system groups.
- Execution-only setting does not invalidate existing service revisions.
  Deterministic lifecycle and refusal tests; actual sudo/Compose acceptance
  on restricted hosts remains open.

## D13 — Worker cache and nonblocking knowledge initialization

- Persistent configurable dense/sparse FastEmbed cache shared by installation
  and runtime; owner-controlled legacy cache import without deleting source.
  Cache-only boot and unchanged server revision; explicit apply restarts
  only the changed native embedding unit.
- OpenCode readiness independent of initial indexing; owned nono background
  writer for initial, watched and periodic reconciliation. One writer and
  coalesced events, no query-triggered duplicate managed refresh.
- Atomic worker-local per-repository counts and lifecycle state, CLI watch
  and local MCP status. Previously committed snapshots remain usable, with
  incomplete/stale state exposed locally. Existing Explorer continues to
  display committed sources; no server changes or migration required.
- Synthetic cache, progress, failure, cancellation and startup regression
  gates; actual worker model, nono/QR and live indexing acceptance open.


## D14 — Managed SearXNG

- Optional host placement in the existing research Compose project, private
  service DNS when colocated, private host binding for a separated broker.
  Existing explicit or implicit external URL declarations remain supported.
- JSON-enabled vendor configuration, persistent cache volume, automatically
  generated independent per-deployment secret; no new agent capability or
  manual engine installation. Existing operator egress and disclosure opt-in
  remain mandatory, including search-engine egress restrictions.
- Deterministic topology/render, credential, sudo and redeploy tests; CI
  additionally starts the actual vendor image and checks local readiness and
  effective JSON settings. Real public search and target firewall acceptance
  remain operator target-host gates.


## P — First-class project isolation, quality and trace exports (planned)

- [ ] P1: canonical project identity/generation/resource grants and project
  CLI; existing workspace entry points become compatibility adapters.
- [ ] P2: project-scoped storage/authentication for all tools and research,
  cold legacy migration with verified backup, reset/delete with revocation,
  generation fencing and confirmed cleanup.
- [ ] P3: isolated OpenCode/nono/Funes/browser/cache state, per-project locks,
  parallel owned LAN servers and explicit project attach/pair; separate
  exclusive backend maintenance from normal concurrent project work.
- [ ] P4: durable correlated events and portable project/session export,
  privacy-safe diagnostics, existing Explorer and monitoring integration.
- [ ] P5: relevance/abstention, token-aware context accounting, research
  evidence quality and explicit incomplete-result handling.
- [ ] P6: offline browser qualification, deterministic full-duration visual
  captures, runtime/WebGL and independent functional checks.
- [ ] P7: real migration/reset, concurrent projects with native Strata
  scheduling, LAN/Android, evidence export and end-to-end quality acceptance.
- [ ] P8: optional long-context backend and KV isolation qualification,
  independent of the project infrastructure change.

See [project-scoped target design](docs/project-isolation.md) and
[Strata serving concurrency](docs/strata-concurrency.md).
Retain Strata/native scheduling; no additional Harness inference queue absent
measured need. Native documented queue behavior has been reviewed, but actual
installed host and end-to-end scheduling are not yet qualified. No special
benchmark project mode or automatic destructive migration.


### First implementation progress

- P1: implemented project enrollment, identity, generation, per-project lease,
  CLI and registered-root compatibility adapter. Project configuration is
  inherited from canonical topology; full project-specific capability editing
  and read-only knowledge import are pending.
- P2: implemented independently authenticated project namespaces, scoped
  gateway/research reads, generation-fenced reset/delete and inventory plan.
  Legacy physical erasure, coordinated backup/restore and host acceptance
  remain pending.
- P3: implemented generation-specific HOME/XDG/cache/Funes, LAN record,
  explicit port reservation/attach/pair and owner stop/recover. No implicit
  exclusive backend restart. Target nono/OpenCode isolation and concurrent
  Android sessions need qualification; idle-confirmed exit learning deferred.
- P4: implemented owner event store, lifecycle/gateway spans and ZIP/JSONL
  export. Continuous remote delivery, detailed component instrumenting
  and project Explorer integration remain pending.
- P5: initial automatic relevance/abstention and bounded context estimator
  implemented for projects; calibrated semantic ranking/tokenizer and
  real quality acceptance remain pending.
- P6: implemented deterministic offline timeline command and digest/WebGL
  diagnostics; browser sandbox qualification and scene-specific functional
  tests remain pending.
- P7: direct Strata queue-check command and local concurrent request,
  isolation, fencing, CLI, export and capture protocol tests. Actual
  NAS/worker/mobile and native queue/slot telemetry acceptance remains open.
- P8: read-only configured capacity inspection and explicit synthetic
  nonce-recall workload command; no verified expanded native context,
  alternate backend, KV isolation or resource qualification.

See [project operations](docs/project-operations.md). No phase is declared
fully accepted from mocked/unit tests alone.


### Second implementation increment

- P2: persistent legacy HTTP/MCP/Explorer admission freeze and drain status,
  independent admin-only backup/thaw, exact legacy collection export with
  full logical vectors/payloads/config and SQLite backup/integrity checks.
  Local independent embedded-Qdrant restore rehearsal verifies point IDs,
  counts, payloads and vectors. Interrupted reset/delete now binds its original
  intent. Production restoration, worker-local coordinated backup and physical
  retirement are still outstanding; no live data was erased.
- P4: continuous owner-side gateway collection, stream-instance identity
  across gateway registrations, transactional cursors, idempotent harvest
  and exact accounting of overwritten remote sequences. Live logs and
  exports no longer require a completed session. A durable gateway-service
  journal and Explorer integration are still outstanding.
- Actual installed Strata parallelism and full physical KV-cache isolation
  (P7 scheduling subtask and P8 qualification) are explicitly deferred.
  Continue P1-P7 project/tool configuration, isolation, migration, quality
  and target deployment acceptance without adding another inference queue.



### Third implementation increment — Long-context support (independent of deferred KV work)

- Shared context contract up to 1,048,576 configured tokens; explicit
  inference-profile ceiling above the prior 262,144 limit, validated worker
  and canonical deployment, scoped gateway acknowledgement, consistent OpenCode
  context/output and configured routing/gateway/header timeouts.
- Independent configurable HTTP request byte cap; no estimator-driven user
  history truncation. Reference selection and final serialized request checks
  use independent token and byte budgets, without reserializing the whole
  long request for each candidate.
- Optional offline, per-alias SHA-256-pinned model tokenizer and serialized
  JSON counts including tools/history; explicit heuristic fallback, reserved
  chat-template/output overhead; numeric backend usage observation on the
  same trace when reported. This is not exact native prompt accounting.
- Capacity inspection on the actual placed inference owner (including split
  worker/inference deployment); direct model metadata if exposed and bounded,
  explicit idle-only byte/token-sized workload with nonce recall and usage.
- Native long-window qualification (including actual backend configuration,
  memory/latency/quality and OpenCode effective compaction) remains pending;
  actual Strata parallelism and full physical KV isolation remain deferred.
  No alternative engine or Harness inference queue has been introduced.


### Fourth implementation increment — Project policies, Explorer, traces and quality

- Project capability policy and effective configuration inspection; strict
  narrowing of approved tools, independent notes/learning/research grants and
  revision tracking. Project owner edits only while stopped.
- Read-only, expiring generation-bound Explorer credentials; concurrent
  inspection, existing source/note/lesson/outcome UI, reset revocation.
- Correlated gateway, research broker/model HTTP and Knowledge API traces;
  server-side bounded Knowledge journal and owner collection; host-owned
  OpenCode/nono/session-memory boundaries. Native internal tool events and
  engine/queue telemetry, crash-proof gateway history and target-host acceptance
  remain open.
- Automatic context ranks direct text hits over path-only matches and screens
  more candidates. Live research uses a usable-document budget, retains unique
  relevant evidence and assesses each topic before moving to the next unresolved
  domain. Lexical screening is not a semantic/visual benchmark.
- Native Strata scheduling and physical KV-cache isolation remain deferred.
  No additional inference scheduler or benchmark mode.


### Fifth implementation increment — Internal tool observability

- Bounded metadata-only OpenCode V2 tool and model-request hooks, managed MCP
  execution and nested local tool spans, with pseudonymous conversation/message
  IDs and propagated HTTP correlation. No raw arguments or response content.
- Project owner collects strict-schema journals and sanitized native nono audit
  events, with sequence deduplication, gaps, unavailable coverage and unclosed
  call reporting. Sandbox producer observations are not trusted authorization.
- Per-project trace/conversation/stage/producer selection, grouped outcome and
  latency summaries, and export coverage metadata; standalone headless capture
  shares an explicit timeline trace.
- Runtime acceptance on the target OpenCode/nono/Chromium installation,
  exact OpenCode-to-stdio MCP tool-call correlation, native engine and queue
  telemetry, and full physical KV-cache isolation remain open. No new sandbox
  permissions or inference scheduler.


### Sixth implementation increment — Approved development toolchains and public packages

- Owner-approved exact executable aliases, per-project narrowing and scoped
  PATH shims; no implicit acquisition of executable tools or broad host grant.
- Project opt-in to a private, bounded download-only npm/PyPI broker on the
  trusted worker. Fixed HTTPS registry origins, no arbitrary URL, redirects,
  credentials, extraction or host execution. Validate registry integrity
  and independently verify the artifact at the sandbox boundary.
- Offline package archive use, project-local cache, correlated MCP and host
  broker telemetry, limits on requests and transferred bytes. No dependency
  graph resolver or automatic native installation/registry proxy yet.
- Actual target nono Unix socket mediation, wrapper dependencies and public
  registry connectivity still require real worker qualification.

### Seventh implementation increment — Persistent objective and quality loop

- Optional normal-project capability: immutable user objective, structured
  vision/acceptance criteria, dependency-ordered milestones and explicit gaps.
- Bounded sequential local draft and independent critique, with one targeted
  automatic public-gap research round using existing admission and budgets.
- Generation-scoped SQLite revision state, compare-and-set mutations, prioritized
  goal context across compaction, scoped MCP status/progress and bounded
  corrective iterations. No new scheduler or sandbox permissions.
- Separate model advisory judgments, reported attempts, actual host-observed
  validation receipts and explicit owner acceptance. Relevant visual-review
  state feeds the next milestone; host browser/build/visual receipts are kept
  distinct from criterion acceptance.
- Metadata-only goal telemetry, CLI objective/history/review, owner-only
  mutation and generation reset coverage. Automatic arbitrary test synthesis,
  calibrated quality scoring, real multimodal and Strata performance, and
  comparative quality acceptance remain open.

### Eighth implementation increment — Measured iteration and final regression

- Owner-enrolled project check policy: fixed approved command/JUnit recipes and
  deterministic local HTML/browser timeline checks, with explicit method/phase
  selection, no new sandbox access or agent-supplied commands.
- Generation/session-scoped check reservation, bounded execution, input digest
  binding, structured results, correction/blocking on failures, and mandatory
  regression of all enrolled recipes at the last milestone. No implicit owner
  acceptance; unconfigured methods still require ordinary advisory reporting.
- Metadata-only check telemetry and MCP status, CLI enrollment/inspection/clear,
  native browser sandbox retained, numeric loop and motion measurements, and
  static launch/capture failure reasons. Independent host review stays separate.
- Real local subprocess and JUnit tests, synthetic capture comparison and scoped
  API/workflow tests. Actual target nono/Chromium and OpenCode request timeout
  behavior, semantic artifact validation, calibrated thresholds and comparative
  result quality remain qualification items.

### Ninth implementation increment — Criterion-linked semantic artifact review

- Extend owner check policy with one bounded semantic recipe, text artifacts
  and/or deterministic fresh browser captures. Explicit local vision alias,
  independent of public research; no new sandbox access or external evaluator.
- Separate local criterion assessment and skeptical second call for optimistic
  decisions, exact evidence IDs and required criterion coverage. Unsupported or
  missing evidence, invalid/truncated outputs, negative decisions and modified
  inputs cannot advance a gated milestone; final cross-milestone regression.
- Generation/session/revision-bound reservation and evidence digests, service MAC
  for reviewer-only mutations, independent 24-call reservation budget, no repeat
  of unchanged negative evidence. Machine observations remain advisory, separate
  from independent host receipts and owner acceptance.
- Prioritize criterion-specific corrections and evidence mapping in MCP/context;
  correlated metadata-only semantic telemetry, bounded history, no raw capture
  persistence or indexing by the reviewer.
- Scoped end-to-end ASGI/SQLite/MCP tests with simulated model responses and actual
  image normalization. Deployed Strata/vision quality, native Chromium/nono,
  OpenCode timeout behavior and comparative artifact improvement are still
  explicit real-installation acceptance work.

### Tenth implementation increment — Practical qualification and independent local vision route

- Owner-side ordinary project qualification: scoped worker/server MCP,
  executable version probes and optional real pinned registry artifacts in the
  normal sandbox, with parent-span correlation and explicit audit gaps.
- Deployment doctor checks managed Prometheus actual target inventory and
  scrape health independently of service readiness; Grafana query acceptance
  remains an owner check.
- Optional distinct owner-managed, private IPv4 vision endpoint, separate
  routing-only credential, no automatic model download or cloud route.
  Two randomized image-grounding requests pass through the configured Gateway.
  Real screenshot semantic assessment uses the existing criterion recipe.
- Target worker/server/Nono/Chromium, registry egress, live vision quality,
  OpenCode hook/LAN behavior and Grafana query acceptance remain unverified
  until these commands execute on the real deployment. Native concurrency and
  KV-cache isolation remain deliberately deferred.
