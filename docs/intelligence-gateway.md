# Intelligence Gateway — one OpenAI-compatible API

## Target architecture

The gateway is a client-independent middleware, not a second coding agent.

```mermaid
flowchart LR
    subgraph worker["Worker: execution boundary"]
        A["OpenCode / other client"]
        M["Local MCPs: knowledge, Serena, SCIP"]
        S["Strata: existing model"]
        E["FastEmbed"]
    end
    subgraph server["Server: persistent and inference API"]
        G["Intelligence Gateway :4000/v1"]
        L["LiteLLM: private model routes"]
        K["Knowledge REST :8001"]
        Q["Qdrant / reviewed lessons"]
        P["Prometheus / Grafana"]
    end
    A --> G --> L --> S
    G --> K --> Q
    K --> E
    A --> M --> K
    G --> P
```

OpenCode and its local MCP processes remain inside nono. The host owns session
registration, systemd services, security checks, curated research and offline
verification. The gateway only reads already indexed and reviewed knowledge;
it cannot run build commands, read live checkouts, call worker-local Serena or
SCIP, or independently certify that an agent completed a task.

## Upgrade existing installation

Stop active clients first. Preserve the existing `.env`, Compose project name,
data volumes, local Prometheus configuration and Strata preset. The exposed
port remains **4000** and the same general API key still works. LiteLLM is no
longer published directly; the new service owns that port.

On the server, pull the feature branch containing these changes. Edit the
existing private `.env` and add a new independent random secret:

```dotenv
HARNESS_GATEWAY_ADMIN_KEY=<new-random-secret>
```

Generate e.g. with `openssl rand -hex 32`; do not commit or paste into the
agent configuration. Fresh deployments can use the existing init-env.sh,
which now creates this secret automatically. When left empty, the new API
still forwards ordinary model requests but workspace registration is disabled.

Rebuild the relevant services; this does not need to start another Grafana:

```sh
docker compose config --quiet
docker compose up -d --build gateway knowledge intelligence_gateway
docker compose ps
```

If using the bundled Prometheus, recreate it to load the new scrape target
(`docker compose up -d prometheus`). If you already host Prometheus/Grafana
elsewhere, add a target for the gateway's accessible host and port 4000,
scraping /metrics/; import dashboards/intelligence.json into the existing
Grafana and select its Prometheus datasource. Keep the existing private bind
address and network controls. For TLS/VPN deployments use those same URLs.

On the worker, upgrade the **non-editable** harness package in the venv that
provides the harness command. Save the new server-side secret once:

```sh
python -m pip install --upgrade .
harness worker set-key --gateway
```

Paste the independent gateway administrator key at the hidden prompt. It is
stored in ~/.config/modern-harness/gateway-admin.key with mode 0600, separate
from api.key. In the existing [server] section of worker.toml add:

```toml
[server]
# Keep the existing host/gateway/knowledge/model values.
intelligence = true
```

Do not create a second [server] section. This turns on startup indexing of the
selected checkouts as well. If the managed lifecycle is already enabled, keep
it enabled; otherwise opt in separately for the full session-level
maintenance described in [managed lifecycle](knowledge-lifecycle.md):

```toml
[intelligence.lifecycle]
enabled = true
```

Normal daily use is unchanged:

```sh
harness work .
# Or same OpenCode App / attach workflow:
harness work . --lan
```

No additional MCP calls or per-project OpenCode provider changes are needed.
The global V2 base config and native project overrides continue to work; a
project that overrides the generated provider/key can bypass enrichment and
should be checked. For explicit named workspaces the approved primary and
siblings are registered automatically. The independent administrator
credential stays on the host. The generated provider receives only a
session-specific key in HARNESS_MODEL_KEY; knowledge MCP uses the existing
HARNESS_API_KEY. The startup IPC probe also checks that nono cannot open the
administrator credential file, if present. Never grant this file to nono.

## What happens behind the API

1. The host registers the selected checkout UUIDs (primary first), model alias,
   actual configured context/output limits, and optional reviewed-lesson/public
   reference flags. No local paths are accepted from prompts or arbitrary
   client headers. A random opaque session credential is issued for the
   foreground session and revoked when it ends. Maximum 128 live
   registrations, 24-hour expiry, in-memory only, one gateway process.
   After gateway restart or expiry, restart the managed agent; no implicit
   renewal is implemented.
2. The gateway accepts /v1/models, /v1/chat/completions, /v1/embeddings.
   Ordinary existing-key requests are unaugmented, including embeddings,
   model benchmarks and internal lesson extraction. Scoped keys allow chat
   with the enrolled alias and model listing. Model aliases and request
   fields are allowlisted; trusted local custom aliases require
   HARNESS_INTELLIGENCE_MODELS in the server .env. Arbitrary routing overrides,
   server-executed tools, remote media URLs, and unimplemented API surfaces
   (e.g. /v1/responses or management) are not supported. Client-side function
   tools, reasoning fields, SSE and usage are passed through to/from LiteLLM.
3. For a fresh text user turn, automatic analysis is deterministic: extract
   up to 4,000 characters, determine eligibility and a conservative remaining
   byte budget. One hybrid query embedding serves up to eight checkout
   rankings plus the optional pre-imported public reference scope, using
   existing Qdrant dense/BM25 retrieval. Current approved lessons with lexical
   overlap are optionally added. Scope and provenance are checked on all
   results; the gateway retains relative path, line, offset and digest (or
   public URL / approved lesson ID). No model rerouting or extra LLM call
   is needed merely to find context.
4. Insert bounded reference data in the original user message, not as system
   instructions. Up to 12 items, at most 12,000 serialized added bytes, using
   a conservative whole-request envelope and reserved output. This is not
   an exact tokenizer or a guarantee of backend context fit. Keep original
   system/developer instructions, tool-call sequence and other fields. Refuse
   inappropriate formats for augmentation, skip oversized whole fragments.
   On exact-prefix tool continuations the same selected block can be replayed
   without another embedding query (8 blocks per session, 10-minute lookup TTL,
   in memory; no raw messages or model replies stored). Cache misses do not
   trigger additional retrieval on tool continuations.
5. Optional gateway-assisted research: when the lifecycle has an approved
   topic with explicit gateway_triggers, a fresh user query that literally
   mentions a trigger but lacks matching selected public references can queue
   its ID (at most two automatic topics per managed session). The host
   collects and revalidates the IDs on normal agent return, merges them into
   the existing topic queue, and runs its existing curated broker lifecycle.
   No prompt, private query, URL or model instruction is accepted for egress;
   the actual public query, license, URL scope and TTL remain operator-owned.
   New material becomes available to subsequent sessions, not retroactively
   to the current inference call. This is a conservative topic/gap heuristic,
   not unrestricted automatic web research. Configure the opt-in triggers
   using [the existing research profile](knowledge-lifecycle.md).
6. The same HTTP request is sent to LiteLLM's internal fixed endpoint with
   the existing server credential. Unavailable or inconsistent knowledge
   falls back to the original request within a 5-second retrieval deadline,
   with an explicit outcome. Streaming is byte-preserving, with no synthetic
   finish events, model retries, or hidden external calls. Disconnects cancel
   the in-progress upstream request or stream. Server transport failure is
   not silently converted to successful completion.

The gateway is not a new authorization boundary for the whole deployment:
the legacy general knowledge key still has single-tenant REST access.
Scoped credentials prevent accidental automatic injection across checkouts;
they do not mitigate a compromised already-authorized agent. Keep all
services on a trusted LAN/TLS/VPN, restrict server/worker egress separately,
and configure LiteLLM routes only to operator-approved local models. The
gateway adds no arbitrary web access or nono grants.

## Verify the actual installation

After the first successful startup/indexing, with no active generation,
run on the worker from a checkout with indexed content:

```sh
harness agent . --check
harness intelligence gateway-check . --query "RPC cancellation and ownership" --idle-confirmed
```

Choose a query about an actual indexed source. The second command explicitly
makes one bounded real local generation, using a distinct enrolled scope,
and checks the context headers and session's last reference report. It prints
enrichment outcome, number of references, checkout UUID/relative source/line/
digest (or lesson ID / public URL), reported usage and finish reason. It fails
on absent/empty enrichment, mismatched provenance or a non-finished response.
It proves injection and actual generation, not that the generated answer
used the references correctly. It does not execute tools or store the answer.

For any HTTP client inspect X-Harness-Context / X-Harness-Context-Items
response headers. Outcomes include enriched, cached, unscoped, continuation,
budget, no_context, unsupported, already_present, retrieval_error. The
scoped session endpoint /internal/intelligence/session/context returns only
the last preparation's reference metadata (no excerpt text or prompts), not
a historical trace. Concurrent requests sharing one token can overwrite the
last report; gateway-check uses its own exclusive token. Source digests
identify stored snapshots, not proof of truth or a passing test.

Knowledge Explorer remains at :8001/explorer for inspecting the actual
stored fragments, notes and approved/pending rules. Grafana's Intelligence
Gateway dashboard shows retrieval decisions, latency, inserted reference
counts and transport outcomes, with no prompt/checkout labels. The gateway
does not persist raw prompts/replies. Review LiteLLM/Strata logging separately.

## Delivery plan and evidence gates

| Package | Current implementation | Remaining qualification / work |
| --- | --- | --- |
| A1 | Stable local API front of LiteLLM; auth, body/field limits, HTTP/SSE streaming and disconnect handling | Real LiteLLM/Strata/OpenCode protocol compatibility, including actual tool calls |
| A2 | Host-issued checkout/model session scope; deterministic turn eligibility and query extraction | Real target nono admin credential isolation and project override checks; richer task-intent classifier |
| A3 | One hybrid embedding across explicit scopes; bounded references, reviewed lessons and tool-loop cache | Real C++ retrieval relevance, exact token budgeting, measured latency and success delta |
| A4 | Automatic imported public retrieval; opt-in host-curated phrase/gap matching and bounded topic-ID handoff to existing broker lifecycle | More capable gap classification and actual broker/egress qualification; no free-form private prompt egress |
| A5 | Transport results and observable context decisions; cached evidence across tool continuations | Trusted agent task/verification events and structured outcome analysis, not inferred from finish_reason |
| A6 | Existing post-session changed-source pending extraction and evidence review retained | Link lessons to actual verified build/test evidence and measured reuse |
| A7 | Source provenance diagnostic, Prometheus/Grafana metrics and existing Knowledge Explorer | Repeated real coding-task benchmarks, retrieval quality and richer historical Explorer views |

The gateway is implemented as an increment, not a finished autonomous
research/training system. Unit/ASGI tests and a real loopback TCP test use
deterministic provider fixtures, including cancellation while waiting for
upstream headers and while streaming. Local regression after a non-editable
package reinstall: `python -m pytest -q -rs` — 99 passed, 3 skipped (executor
denies Unix socket creation). Python compile, YAML/JSON/XML parsing and
whitespace checks passed. Docker Compose was not installed in the executor.
The actual NAS/Strata/nono installation and coding quality gates must still
be run.

## Rollback

For context-only rollback set server.intelligence = false before the next
worker launch. The normal key is used and the gateway stays a raw local
chat/embedding proxy. If the independent secret is removed, recreate only
the intelligence gateway. For an API-topology rollback stop the
intelligence_gateway container first, then restore the previous Compose
configuration (which published LiteLLM on port 4000) and recreate gateway;
preserve persistent volumes and local configuration. Never run two
containers publishing the same address/port. No knowledge schema migration
or removal is required by this increment.
