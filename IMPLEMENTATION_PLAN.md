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
- [ ] Repository identities, scoped retrieval and automatic change tracking.
- [ ] Crash-safe source replacement, writer coordination and index recovery.
- [ ] Real embedding and repository retrieval evaluation, token-aware chunking, optional semantic symbol resolution.

## L5 — Tools and memory
- [x] Authenticated REST and MCP tools; explicit SQLite memory.
- [x] Local worker MCP write tool for explicitly approved project notes.
- [ ] Live OpenCode V2 acceptance for local write tools.
- [ ] MCP network/auth acceptance and optional scoped authorization; document single-tenant boundary.
- [ ] Backup/restore and memory lifecycle checks.

## L6 — Integration and release
- [x] Versioned client configuration and setup guide.
- [ ] Validate new CI tests and full real deployment; benchmark task success/time to successful build, not only tokens per second.
- [ ] Record compatible version matrix, security review and release checklist.

Checked items denote implemented repository work unless an explicit validation result is stated. Real engine and hardware tests are not implied.
