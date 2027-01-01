# Consolidated intelligence and knowledge lifecycle (E)

[Docs](README.md) · [Knowledge](knowledge.md) · [Project operations](project-operations.md)

**Technical reference — consolidation of the shared knowledge lifecycle.** Use the current project CLI for new work.

```mermaid
flowchart LR
    A["Approved sources"] --> B["Reconcile & index"]
    B --> C["Scoped retrieval"]
    C --> D["Agent task"]
    D --> E["Observed outcome"]
    E --> F["Review candidates"]
    F --> B
```

The following contracts describe how indexing, retrieval and review share one lifecycle, not separate stores.

This work consolidates K1–K7 and A1–A7, not a second agent framework. Keep
the OpenAI-compatible Intelligence Gateway, one Knowledge service and the
existing sandboxed MCP adapters. No new required service, port or database.

## Upgrade and one-command operation

Upgrade/rebuild both Knowledge and Intelligence Gateway (`harness deploy apply
--install` on their Compose owners), and update the trusted non-editable
Harness package on the agent host. No data volumes or keys need replacement.
New clients require the updated Knowledge catalogue API. The old digest-only
local manifest is automatically upgraded once with verified fragment counts,
without re-embedding matching content, changing checkout identity or clearing
the active collection.

In the canonical TOML, for approved repositories:

```toml
[gateway]
intelligence = true

[intelligence.lifecycle]
enabled = true
learn_on_exit = true
# Optional: send compact outcome history to Knowledge Explorer.
publish_outcomes = true
```

If `publish_outcomes` is enabled, save the **same independent review key**
already configured on the Knowledge host using `harness key set review` on
the trusted agent host. This key is not passed into nono/OpenCode or the
gateway. It also authorizes manual lesson review; only give it to the
trusted operator host. If disabled, history remains local. The runtime
does not implicitly enable learning or public research for existing
non-opted-in deployments.

Daily: `harness work .` (or `harness work . --lan`). No new MCP to install.
Keep existing explicit Serena pins, SCIP profiles, curated research and
verification enrollment from [knowledge lifecycle](knowledge-lifecycle.md).

## E1: authoritative incremental synchronization

Each refresh compares local digests *and expected fragment counts* with a
scoped server catalogue. Lost, mixed-digest or partially restored sources
are reindexed even if local tracked text is unchanged. Current matching
sources skip parsing/embedding. Orphaned indexed sources under the enrolled
root are reconciled, including after an interrupted manifest write. Unscoped
legacy data and unrelated checkout IDs are untouched. The catalogue scans
payload metadata in Qdrant pages (no embeddings/text); it is not a new
persistent index. This repairs inconsistent state on refresh; it is not
transactional Qdrant snapshot isolation across process crashes.

A source removed in Explorer is removed from current stored state, but if
it remains in an approved checkout's ingestion scope it will be restored
by the next sync. To stop ingestion, change the checkout enrollment or
tracked/eligible inputs. Refresh remains startup, query-triggered and
end-of-session, not a background filesystem watcher.

## E2–E3: shared retrieval and tool selection

Gateway, MCP task context and prepare_task share one query embedding for
independently ranked approved checkout scopes (and optional imported public
corpus), validated response scopes and primary-first interleaving. Explicit
qualified/backtick identifiers receive a bounded exact lexical lane before
hybrid hits; these are not compiler-resolved definitions. Lesson retrieval
ranks claim terms across historical approved records before bounded freshness
checks, rather than considering only recent unrelated lessons.

The existing prepare_task also includes bounded current SCIP candidate
locations and relationships when the graph is enabled and an explicit
identifier is present; stale graph results are refused. Configured Serena
live navigation is suggested for exact definitions/references. Serena and
graph execution remain inside the nono boundary, never on a remote gateway
container. The gateway itself only retrieves server-indexed data, cannot
run tools or read local files. It still queues only operator-approved public
topic IDs through the existing broker policy.

## E4–E6: observed outcomes, learning and verification

At session exit the gateway exposes bounded counters and injected lesson
IDs to the host before scope revocation. No prompt, response, tool argument,
raw command output, source text or authentication token is persisted in
the audit. A scoped gateway injection is not proof of actual model use;
HTTP completion is not task success.

The existing host lifecycle report links candidate IDs, newly/removed
source counts, gateway observations and configured offline verification.
A passing evidence record requires fresh nonzero JUnit with unchanged
inputs and the same final workspace snapshot, with a primary owner gate;
failed, changed, missing and unverified outcomes remain explicit. Tests
cover enrolled checks, not all behavior or the correctness of a claim.
Candidate review remains independent; there is no automatic approval,
weight update or model training. Stale evidence is refused by retrieval.

With publication enabled, compact immutable per-session records live in the
existing Knowledge SQLite volume, with repository IDs and lesson IDs
validated. Publication uses the existing independent operator review key.
A failed or interrupted prior publication is retried at the next opted-in
session (at most three from the same workspace); no previously local-only
history is uploaded implicitly. Publication failure does not invalidate
the durable local report or pretend the server received it.

```bash
harness intelligence history .
harness intelligence lifecycle-status .
harness knowledge outcomes
```

## E7: controlled model comparison

Create an operator-owned JSON file outside writable checkouts, e.g.:

```json
[
  {"id":"rpc-owner","query":"What type owns the RPC request lifetime? Answer with only the exact type name.","expected":"ReplaceWithActualType"}
]
```

Use real gold answers from your projects, not the placeholder above. Then:

```bash
harness intelligence benchmark-model . --cases /path/to/cases.json --repetitions 3 --idle-confirmed
```

Both variants use the exact same configured model, inputs and output
limits, alternate order, and differ only in scoped gateway enrichment.
No tools, edits, learning, free-form public research or approval. Errors
and incomplete responses count as incorrect. The host stores a report
with per-case correctness, context outcome, latency and optional token
usage, plus case and input digests—not prompt or answer bodies. Discard
results if inputs changed; keep the indexed snapshots stable and stop
other model clients for the run. The existing `benchmark-context` remains
the recall/latency test against exact source locations. Neither benchmark
substitutes for repeated real coding tasks with independently enrolled
build/test gates.

## E8: Explorer

Open the existing Knowledge URL + `/explorer` → **Session outcomes**.
See scoped recent counts, verification state, snapshot and JUnit digests,
candidate and injected lesson IDs with inspectable current evidence. Page
through history; summary covers the most recent 1000 published sessions
in the selected scope. Local-only outcomes are visible via the history
command, not magically copied to the server.

## Remaining acceptance

Real Strata, actual nono/OpenCode, real Serena/clangd and SCIP producers,
SearXNG egress, embedding throughput and user project verification must
be exercised on target hosts. No unapproved public queries, cross-host
filesystem access, new agent execution outside nono, or autonomous
correction of a running agent's failed build. Real repeated coding-task
success/time comparisons and continuous file watching remain open;
do not infer quality improvements from injected item counts alone.

Follow-on: [F live public research](live-research.md) adds explicitly enabled same-turn discovery and on-demand MCP requests; the E default and benchmark remain local.
