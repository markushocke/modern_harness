# Code intelligence pilot

[Docs](README.md) · [Managed tools](managed-intelligence-tools.md) · [Qualification](qualification.md)

**Historical pilot.** Do not use this as a fresh deployment recipe. The current [setup](setup.md) and [project CLI](cli.md) supersede legacy unscoped onboarding; this page records the original mechanisms and acceptance tests.

**Update:** see [second integration increment](intelligence-next.md) for the automated installer, SCIP import, refresh, research, model extraction and independent reviewer key. It supersedes the earlier pilot commands and remaining-work descriptions below where they differ.


This is an opt-in implementation increment for K1, K3, K5 and K7. It is not a
claim that Serena/clangd, a graph, or an external research service has passed
the actual worker/server acceptance. The existing worker/server topology is unchanged.

## Configure and run

The easiest useful improvement requires no third-party tool installation. In
your existing private harness.toml add:

```toml
[intelligence]
auto_index = true
task_context = true
```

Only enable auto-index for approved repositories whose tracked content may be
stored in the existing knowledge service. Tracked, allowed text and PDF input
is incrementally synchronized at a fresh standalone or LAN agent start, after
the IPC denial check and before launching OpenCode (for LAN, a separate nono
preflight runs before the server readiness deadline). Attach does not start
another index job. Unchanged text is hashed but not reparsed/re-embedded.
Deleted and renamed sources are removed on refresh. Existing checkout scopes
and the shared manifest/lock are retained. The existing explicit MCP checkpoint
tools remain important after edits. This is not a background file watcher; new
untracked files and compilation database changes do not trigger graph rebuilding.

The optional `harness_knowledge_context_for_task` tool retrieves three hybrid
hits per approved checkout, interleaves primary-first by local rank, and returns
at most 12 excerpts within a configurable character budget. It is a context
selection pilot, not a global score, token budget, reranker or semantic graph.
Verify retrieved snippets against live files before editing.

```sh
harness intelligence status --workspace example_platform
harness agent --workspace example_platform --check
harness work --workspace example_platform --lan
```

## Serena / clangd qualification

Read the upstream [C++ setup](https://oraios.github.io/serena/03-special-guides/cpp_setup.html)
and [configuration](https://oraios.github.io/serena/02-usage/050_configuration.html)
for the **exact installed revision**. No automatically downloaded packages or
language servers are required or authorized by Harness at agent runtime.

1. Outside nono, install an explicitly selected and reviewed Serena revision in
   a dedicated Python venv outside all source checkouts and the writable Harness
   cache. Resolve/lock dependencies as part of this operator action. Install an
   appropriate clangd (e.g. LLVM 18 when matching your compiler). Do not use
   a floating uvx/Git URL as the launch command. Use sha256sum on both installed
   entrypoints, and record exact Serena revision and clangd version. The current
   checks pin entrypoint bytes, **not the full installed dependency tree**.
2. Generate compile_commands.json using the real build configuration
   (`-DCMAKE_EXPORT_COMPILE_COMMANDS=ON` for compatible CMake generators).
   Place the file or a link into the repository root, pointing only into an
   approved checkout; build directories outside approved roots are not granted
   automatically. Prepare Serena project configuration explicitly, with
   `language_servers: [cpp]`; do not override `ls_specific_settings` in it.
3. Create a dedicated Serena configuration outside the checkout using the
   installed revision's template. In it disable the dashboard and pin the
   language server:

   ```yaml
   web_dashboard: false
   web_dashboard_open_on_launch: false
   ls_specific_settings:
     cpp:
       ls_path: /usr/bin/clangd-18
   ```

   The exact ls_path must match the clangd field in harness.toml. Other
   prerequisites of the installed upstream tool must already exist locally.
   Review the version-specific configuration and project settings before use.
4. Fill in the `[intelligence.semantic_navigation]` block from the worker example.
   The launcher validates paths and hashes, compile database shape and the
   selected project's basic configuration. It grants the dedicated installation
   and clangd read-only; existing nono checkout grants and network allowlist
   stay unchanged. Serena is run as a stdio child through a small MCP proxy; it
   receives no Harness key, uses a disposable managed-cache data directory,
   and exports exactly get_symbols_overview, find_symbol and
   find_referencing_symbols. It starts only for the selected primary checkout.
   No editing, shell execution, project switching or memory tools are proxied.
   The filtering is not a new OS security boundary; nono remains the boundary.
   Upstream project files are writable within a writable checkout and are not
   protected policy. Do not treat an untrusted repository as a trusted runtime.
5. Run status and agent --check, then actually exercise symbol definitions and
   references in the sandboxed OpenCode session with a known overloaded/template
   C++ API and cross-file caller. Verify sources and compiler resolution;
   change a source and retest, test shutdown, and confirm external network and
   privileged IPC denial on the real worker. The check verifies the MCP
   handshake/catalogue but does not prove correct semantic answers. A version
   with incompatible CLI flags or tool schemas is not qualified.

## Fixed retrieval benchmark (K3/K6 first increment)

Create a small gold-case file using known real symbols and their expected
fragment locations. A line is optional; when specified it must be the exact
stored fragment start line, not merely a line somewhere inside a fragment.

```json
[
  {
    "query": "Where is the RPC server composed?",
    "expected": [{"repository": "app", "relative_path": "src/server.cpp"}]
  }
]
```

```sh
harness intelligence benchmark-context --workspace example_platform --cases cases.json
```

This reports recall of expected source locations, returned fragment counts,
characters and query latency for primary-checkout hybrid search vs the bounded
workspace context tool. Both use the same character budget. It is an explicit
read-only benchmark of the existing index, not a coding-task or model-quality
benchmark. Real gold cases, repeated controlled model runs, build/test and
compiler/graph retrieval evaluation remain necessary.

## Candidate lessons (K5 first increment)

Update/rebuild the existing server knowledge service from this branch to use the
new Lessons API and Explorer tab; the worker startup-index and navigation
pilot uses existing endpoints and does not require the Lessons API.

No automatic model extraction or approval yet. An operator can explicitly
submit a candidate based on an indexed source. Obtain the actual checkout ID,
fragment source, line, offset and digest using the existing knowledge inspect
command or Explorer. Save a JSON object with fields `repository_id`, `kind`
(one of fact/rule/decision/failure/procedure), `claim`, `model` (e.g. manual
or actual model identifier) and `evidence` (list of source/line/offset/digest
objects). Then:

```sh
harness knowledge propose candidate.json
harness knowledge lessons --repository-id CHECKOUT_ID
harness knowledge review 1 approved
# or: harness knowledge review 1 rejected
```

The server validates exact scoped fragment evidence. The Lessons tab in
Knowledge Explorer shows pending, approved, rejected and stale records, their
source IDs, digest, model and review controls. On listing or review, changed or
removed persisted evidence (including an embedding collection change) makes a
pending/approved lesson permanently stale. Refresh the source index first after
live edits. Text is still a proposed claim; the digest verifies evidence
identity, not the truth of the claim. Approved records are not automatically
injected into agent prompts. There is no model-driven extraction, validated
build/test evidence or independent reviewer authentication yet; like the existing
REST API, the shared credential is a single-tenant trust boundary. Do not
store secrets or raw chats, or grant an agent permission to approve its own
lessons. Existing notes remain separate. Existing SQLite memory backups must
include the new lessons table.

## Remaining release sequence

- K1: run the above real-worker semantic+security acceptance. Pin the full
  dependency environment and record version compatibility.
- K2: pilot CGC and scip-clang on the same C++ build and Python fixture;
  compare CBM on known references, incremental deletion, index size and time.
  Do not activate competing graph MCPs or choose a default before measured
  evidence. Define a per-checkout graph generation fingerprint including
  compilation database and tool versions; graph links/status in Explorer.
- K3: file-event/coalesced tracking and graph invalidation, resource limits;
  extend the retrieval benchmark to navigation and graph with real reference cases.
- K4: broker in a separate egress zone. No generic crawler tool or public
  DNS/HTTP grants in the agent. Require public-address validation at connection
  time, DNS and redirect checks, size/time/type limits, sanitized queries and
  explicit source provenance. Docling/SearXNG only after fail-closed tests.
- K5: local, schema-validated extraction using the configured coding model at
  an idle checkpoint; real test evidence and independent review boundary.
- K6: repeated fixed tasks and actual build/test verification, compare success,
  time to successful build, tokens, evidence and resource usage across the
  same model/config. Optional isolated browser/vision only with real support.
- K7: setup/upgrade/backup, compatibility matrix, complete NAS and worker
  acceptance including bad pins, offline behavior, lifecycle and resource usage.
  Keep all unqualified tools disabled by default.
