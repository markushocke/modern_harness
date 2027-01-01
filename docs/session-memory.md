# Optional project session memory (H)

[Docs](README.md) · [Managed tools](managed-intelligence-tools.md) · [Project operations](project-operations.md)

```mermaid
flowchart LR
    S["Project session history"] --> F["Local Funes recall"]
    F --> A["Current project context"]
    K["Scoped Knowledge index"] --> A
```

Memory and source retrieval are different. Optional recall can provide prior context; it cannot establish that a previous finding remains true. A fresh generation does not reuse the previous project's session-memory namespace.

Funes is an additional retrieval backend, not a model or another deployment
service. It does not replace the scoped server-side Knowledge index, compiler
navigation or reviewed lessons. No Funes publishing, registry, polling of
unrelated projects, cloud sync, or upstream agent hooks are installed.

## Enable on the OpenCode worker

The normal installation is declarative:

```toml
[intelligence.session_memory]
enabled = true
version = "1.14.0"
```

```sh
harness deploy apply --install
```

Harness verifies the upstream tagged release and prepares the local models
on the agent placement. See [managed intelligence tools](managed-intelligence-tools.md).
For a manually downloaded artifact or an offline installation, use the
trusted upstream Funes release artifact for the worker architecture
and verify its expected SHA-256 from a trusted source independently. This
installation is deliberately not a remote script execution. For example
(replace the three local artifact inputs with the real release values):

```sh
harness intelligence funes-setup --workspace example \
  --funes-binary /path/to/verified/funes \
  --funes-version 1.14.0 \
  --funes-sha256 "$FUNES_SHA256" \
  --download-models
```

See the upstream project at <https://github.com/huggingface/funes> for the
release and CLI format; only the pinned CLI interface is used here. The
explicit prewarm downloads dependency models using synthetic content, without
forwarded tokens or private history. Omit the download flag if a dedicated,
already populated model cache is supplied with `--funes-model-cache`.
Installation verifies the artifact and version, and atomically writes the
optional `[intelligence.session_memory]` table in the existing harness.toml.
`--install-only` leaves the configuration unchanged. Do not copy the worker's
actual paths or hashes into the repository. This feature is opt-in because it
persists potentially sensitive session text.

Then run the normal commands:

```sh
harness agent --workspace example --check
harness work --workspace example
```

Use a project path instead of `--workspace example` for a single checkout.
After enabling, OpenCode uses a **new isolated XDG data directory** for that
selected workspace/primary. Earlier global OpenCode history is not migrated.
Disable capture and recall for an individual launch with
`harness work --workspace example --no-session-memory` (normal OpenCode history
behavior resumes). Remove the optional TOML table to turn it off permanently.
No extra daily service/start command is needed.

## Boundary and semantics

- Worker-owned scoped state under `$XDG_STATE_HOME/modern-harness/worker/session-memory/`
  (default `~/.local/state/...`), keyed by the exact approved selection.
- Managed pre/post-OpenCode maintenance reads the scoped V2 SQLite store
  using a version-specific fail-closed read-only schema. It extracts only
  bounded user/assistant text, not tool logs, system messages, reasoning or
  attachments. Obvious secrets are omitted; this is **not** comprehensive DLP.
- Funes indexing runs in its own nono execution with **blocked networking**,
  read-only approved checkouts, pinned executable and read-only model cache.
  It cannot receive the gateway/admin credentials. Explicit validated
  JSONL inputs and digest receipts avoid repeated successful indexing.
- The agent starts in its original isolated nono network with only selected
  memory state added to the filesystem grants. A sibling file canary and
  host socket canary must be denied. The Funes CLI child receives an
  isolated HOME and cache, no inherited API tokens, offline settings and
  explicit local-only commands. No new domains/sockets are allowed.
- MCP name: `session_memory`. Only `recall(question, limit)`,
  `get(session_id, first, last)` and `status()` are exposed. A real stdio
  tool-catalogue handshake is included in `harness agent --check`. The
  existing `harness_knowledge.context_for_task` automatically attempts
  session recall inside its shared context size budget. Gateway-only clients
  do not receive the local Funes store automatically.
- Past conversations are **untrusted historical evidence**, not approved
  facts/lessons. Edited/deleted previously emitted turns are reported as
  partial when detected, not silently rewritten into Funes's append-only
  index. Reset the isolated memory state manually while no session is
  running if erasure is required; deletion of a session in OpenCode is not
  an erasure guarantee. There is no migration or automatic compaction yet.
- With lifecycle/outcome publication enabled, Explorer and history show
  status/counts for captured sessions, turns, edits and truncation. No raw
  transcript is sent to the server by the maintenance/observability path.
  An agent may use recalled text in its ordinary local model requests.

## Measuring recall

Select gold cases from your own synthetic or non-sensitive historical sessions.
The session IDs come from local Funes recall results (hashed IDs).

```json
[
  {"id":"cancel", "query":"What did we decide about cancellation?",
   "expected_session":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
   "expected_text":"stop token"}
]
```

```sh
harness intelligence benchmark-memory --workspace example --cases memory-gold.json
```

Runs offline in nono and saves gold hits, timings, input digest and status
without prompts or recalled text. The presence of an expected ID and substring
is a retrieval check, not a measure of truth or task success.

## Acceptance

Automated tests cover scoped extraction, filtering, stable append-only
sequence, idempotent receipts, stale/edit detection, bounded local tools,
separate sandbox argv and checksum rejection. Actual release binary, its
model cache, OpenCode's installed V2 schema and nono isolation still require
the target-host check and real two-session recall benchmark. Funes is not a
mandatory dependency of server deployment or a claim that the model improved.
