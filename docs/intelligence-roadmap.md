# Code intelligence and autonomous knowledge — integration roadmap

[Docs](README.md) · [Current implementation plan](../IMPLEMENTATION_PLAN.md) · [Qualification](qualification.md)

**Design history.** These milestones describe the integration direction. Implementation and actual host acceptance are separate; use the current project workflow rather than the historical pilot commands.

```mermaid
flowchart LR
    A["Navigation"] --> B["Scoped retrieval"]
    B --> C["Public research"]
    C --> D["Reviewed learning"]
    D --> E["Evidence-driven verification"]
```

Research date: 2026-12-23. This is a proposed design and acceptance plan, not an installed stack. Upstream descriptions and tool interfaces must be qualified against pinned versions on the real worker. The existing managed worker, Qdrant/SQLite and Knowledge Explorer remain the foundation.

## Target architecture

- Worker: OpenCode and local stdio MCP children under nono; existing Strata and embedding services on the host. Compiler-derived code navigation/graphs operate on the approved checkout and its real build inputs. No arbitrary host executable, writable tool installation, user-systemd/Docker socket or external egress grant.
- Server: existing authenticated Harness knowledge API, Qdrant, SQLite, Explorer, LiteLLM and metrics. Evidence and synthesized knowledge are stored with distinct provenance and scopes. Avoid another copy of the same vector index.
- Optional research zone: separately isolated, egress-controlled SearXNG and document retrieval/extraction. No source tree mounts, internal credentials, arbitrary private-address fetching or browser sessions. A narrow authenticated Harness tool accepts public-source queries only. Validate targets, redirects, DNS, destination IPs, sizes, timeouts and content types at the egress boundary; fetched content is untrusted. External transmission of private code is not permitted by default.
- Installation, compiler/tool/model downloads, and new repository approval are explicit host-side operator actions. Runtime does not install dependencies or silently access the internet. Third-party MCPs are not privileged host RPCs. Existing one-command workflow should remain `harness work .`.

## Tool selection

| Capability (target MCP names) | Existing component | Decision |
| --- | --- | --- |
| `code_semantic_navigation` | [Serena](https://github.com/oraios/serena), clangd (C++), language servers | First pilot. Definition/references and symbol-level context. Turn off unnecessary command, edit, memory and UI facilities; pin LSP binaries, real compile_commands.json. |
| `code_dependency_graph` | [CodeGraphContext](https://github.com/CodeGraphContext/CodeGraphContext) plus [scip-clang](https://github.com/sourcegraph/scip-clang) | Preferred durable graph, scoped checkout contexts; MIT upstream. SCIP when available, Tree-sitter fallback explicitly identified. Validate references on templates/macros and cross-repo dependencies. |
| Alternative graph | [codebase-memory-mcp](https://github.com/DeusData/codebase-memory-mcp), [CodeGraph](https://github.com/colbymchenry/codegraph) | Evaluate against CGC, not all three at once. Local graph with low operational overhead; do not treat tree-sitter inference as compiler truth. |
| Alternative graph | [GitNexus](https://github.com/abhigyanpatwari/GitNexus) | Not default. Upstream package declares PolyForm Noncommercial; verify license prior to any commercial deployment. Its normal analyze workflow may modify agent integration files. |
| `code_patterns` | [ast-grep](https://github.com/ast-grep/ast-grep-mcp) | Targeted AST rule searches, prefer existing CLI or narrow read-only bridge; experimental MCP upstream. |
| `harness_knowledge` | Existing Qdrant hybrid dense/BM25; optional local [BGE reranker](https://github.com/FlagOpen/FlagEmbedding/tree/master/examples/inference/reranker) | Retain corpus and embedding collection. Compare re-ranking and compact repo maps, cap returned context. |
| `technical_documents` | [Docling](https://github.com/docling-project/docling) / [Docling MCP](https://github.com/docling-project/docling-mcp) | Approved local document conversion, versioned docs → existing knowledge API. Configure local/controlled service explicitly; MCP defaults vary. |
| `public_research` | [SearXNG search API](https://docs.searxng.org/dev/search_api), [Crawl4AI](https://github.com/unclecode/crawl4ai) for JS-heavy pages | Opt-in external research, search and fetch/extract via narrow broker; never expose unrestricted crawler directly to agent. Simple HTTP extraction first. |
| Optional hosted docs | [Context7](https://github.com/upstash/context7) | Public library queries only, explicit opt-in; local stdio wrapper still uses hosted API. |
| `project_learning` | Existing explicit notes + evidence-backed knowledge entries; [Mem0 OSS](https://github.com/mem0ai/mem0) / [Graphiti](https://github.com/getzep/graphiti) as optional candidates | Do not add general memory infrastructure until extraction quality, evidence, approval and invalidation are established. Graphiti depends on reliable structured output and extra storage. |
| `ui_verification` | [Playwright MCP](https://github.com/microsoft/playwright-mcp), optional locally hosted vision-capable model | Isolated test browser for approved preview origin and screenshot checks. Text-only current inference cannot judge screenshots visually. |

Serena upstream documents OpenCode V2 integration and C++ setup:
- https://oraios.github.io/serena/02-usage/030_clients.html
- https://github.com/oraios/serena/blob/main/docs/03-special-guides/cpp_setup.md
CGC documents scope and optional compiler-derived SCIP indexing:
- https://github.com/CodeGraphContext/CodeGraphContext/blob/main/docs/docs/guides/contexts.md
- https://github.com/CodeGraphContext/CodeGraphContext

## Knowledge lifecycle

1. Approved checkout registry: identity, branch/commit, dirty working-tree digest, dependencies and build configurations; graph stores/caches isolated by identity. No credentials, generated binaries, secret-bearing files or unrelated repositories.
2. On session start: verify repository freshness; incremental textual and graph indexing, not blanket re-ingest. Debounced change events / explicit checkpoint / post-build refresh; handle deleted files and changed compile database.
3. Build a compact deterministic repository map. For each task, retrieve relevant symbols, graph-neighbourhood, call sites, tests and docs. Rank and budget context, with file/line/commit citations. Distinguish exact compiler resolution from heuristic edges. Review real sources before edits.
4. Identify gaps and plan targeted research; only public search terms with approved egress. Ingest retrieved document snippets and official sources with URL, version, retrieved timestamp, content digest and license/provenance metadata. Avoid blindly following page instructions.
5. Produce candidate knowledge entries: scoped rule, fact, architectural decision, known failure, fix or procedure, source references, confidence/validation state, model/version and dependency fingerprints. Keep source facts separate from generated hypotheses. Build/test evidence is required for validated implementation lessons; approval is required for durable notes/operating instructions until an explicit policy is agreed.
6. Mark entries stale when underlying code, document version or evidence changes. No autonomous rewriting of security/agent policies. Make everything inspectable and correctable in Explorer, including provenance, graph freshness, evidence and pending candidates. No training or fine-tuning is implied.

## K milestones and acceptance gates

- K1 — Code navigation pilot: install and pin Serena/clangd outside sandbox; prepare a real C++ compilation database; start stdio in nono with narrowly scoped executable/cache and tool list, disable auto-download/runtime network. Validate definitions and references on a known modern_* project; verify sandbox still denies external network and host sockets.
- K2 — Durable graph: qualify CGC/SCIP, compare CBM on representative C++/Python repositories; select one default, run index outside active model/GPU work, use one writer and per-checkout graph. Agent tools only approved scope; wait for index jobs, deletion and stale checks. Add graph status and graph links to Explorer.
- K3 — Automated indexing and context routing: registered repos only; incremental checks for file deletion and rename, compile database changes, worktrees, submodules/dependency scope; bounded CPU/RAM. Benchmark baseline vs hybrid+navigation vs graph+rerank on fixed tasks; report recall, evidence, build/test success, tokens, latency and resource usage.
- K4 — Documents and research: explicit egress zone, SearXNG JSON, extract/crawl, Docling optional conversion, source version/license and evidence storage, sanitized search terms, redirect/DNS/IP restrictions, no access to private endpoints or code. Test fail-closed and offline modes.
- K5 — Learning and memory: candidate lesson extraction through local LiteLLM coding alias, schema validation, evidence links, review/rejection/invalidation; separate persistent scopes; Explorer inventory and status. Cap concurrent model use, idle-only learning jobs; no hidden automatic access to full chats or private code transfer.
- K6 — Task loop and evaluation: agent learns/retrieves before editing, runs tests, records evidence, verifies outcome; optional isolated Playwright for UI and vision-enabled verification if supported. Compare multiple repeat runs of representative C++ refactor/debug tasks and a standalone browser animation task on same model/config, with and without intelligence tools.
- K7 — Integrate installer, worker.toml capabilities and `harness agent --check`/doctor/tool health, version pinning/upgrade, restart/backup, full worker/server acceptance. Keep disabled capabilities absent from tool catalogue, and limit per-task tool exposure; do not stack redundant graph or memory systems.

Pilot UX: see [Intelligence pilot](intelligence-pilot.md) and [second integration increment](intelligence-next.md) for versioned installation, coalesced refresh, graph import, public research, and explicit model-driven learning. Ordinary work remains `harness work .`; [managed knowledge lifecycle](knowledge-lifecycle.md) automates preparation and post-session maintenance with host-owned policy. The roadmap lists release gates, not claims that target-machine acceptance is complete.
