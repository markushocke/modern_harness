# Implementation plan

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

- [x] Named multi-checkout workspaces, individual nono grants, global OpenCode base and workspace-scoped MCP tools (real sandbox acceptance pending).
- [ ] K1: Serena + clangd semantic navigation, pinned local stdio MCP in nono.
- [ ] K2: scoped compiler-aware code dependency graph (CGC/SCIP pilot, compare CBM).
- [ ] K3: automatic incremental tracking and task-aware context routing; benchmark.
- [ ] K4: isolated public research, document conversion and evidence ingestion.
- [ ] K5: evidence-backed learning, candidate review, invalidation and Explorer inventory.
- [ ] K6: test-driven feedback loop and optional isolated visual verification; quality evaluation.
- [ ] K7: managed installation/configuration, tool health, upgrade and acceptance gates.
