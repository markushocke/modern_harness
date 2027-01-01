# Managed knowledge lifecycle

[Docs](README.md) · [Projects](project-operations.md) · [Knowledge](knowledge.md)

```mermaid
flowchart LR
    S["Start session"] --> I["Reconcile sources"]
    I --> R["Retrieve on demand"]
    R --> V["Verify work"]
    V --> E["Record observed outcomes"]
```

For normal enrolled work use `harness project start demo`. The historical `harness work` commands below describe the legacy lifecycle.

One opt-in, one normal command. This is a host-owned orchestration layer around
the existing worker, MCP, graph, research and verification components. It is
not another agent framework. For the client-independent automatic request
enrichment layer, see [Intelligence Gateway](intelligence-gateway.md). It does not install models/tools from OpenCode.

## Basic activation

After upgrading the server-side Knowledge container and the **non-editable** worker
package from this branch (preserve the existing configuration and credentials),
add to the host-owned `~/.config/modern-harness/harness.toml`:

```toml
[intelligence.lifecycle]
enabled = true
```

This enables existing startup indexing, bounded task context, a 60-second
background refresh (or your explicitly configured nonzero interval), and
session-end learning from changed tracked files or explicit MCP checkpoints.
The model is your configured local gateway coding alias. No additional key
or agent commands are needed. As before, only authorize repositories suitable
for internal knowledge ingestion; do not index secrets.

From the approved checkout:

```sh
harness work .
# Or use an explicitly configured group:
harness work --workspace platform
# Or keep the app and TUI connected to the same managed LAN server:
harness work --workspace platform --lan
```

`harness agent` uses the same lifecycle with already running worker services.
`harness attach` and `harness pair` do not start a second lifecycle.
`harness agent --check` checks the enabled MCP catalogue without running
maintenance stages. `--no-lifecycle` skips the new stages for a session, not
the existing opt-in background indexing.

Inspect the actual worker-local progress (no server upgrade required):

```sh
harness index-status --workspace platform --watch
```

The local `harness_knowledge.index_status` MCP and statistics expose the last
pass state and per-repository file counts. Until a pass completes, retrieval
uses committed source snapshots and can be incomplete or stale. The Knowledge
Explorer continues to show stored sources, not worker-local job progress.
A failed or interrupted pass is visible and later reconciliation repairs it.

## Stages and ownership

1. Worker lifecycle is still owned by systemd user services. A cooperating
   managed session holds a host lock (one active lifecycle/session using this
   config on a worker, including a --no-lifecycle override).
2. Prepare installed/pinned Serena for the selected primary C++ checkout;
   create its missing read-only project config only if explicitly writable and
   the compilation database exists. Do not overwrite an existing config. If
   preparation/pins fail, omit that MCP for the session and record the failure.
   Install/pin the tool once with the existing `harness intelligence setup`.
3. If a pinned compiler producer is enrolled, generate or reuse its current
   SCIP graph in an independent **offline nono** run. On graph failure omit
   the graph MCP for the session rather than use old/incompatible output.
4. Refresh explicitly curated public documents/topics when due through the
   separately deployed broker; only host-owned literal URLs/queries are sent.
5. Capture bounded raw hashes of eligible tracked writable sources. OpenCode
   launches in nono without waiting for the initial indexing pass. The owned
   background worker indexes the selected primary first, then other approved
   repositories, one source request at a time; it coalesces filesystem events
   and performs periodic refresh there, not in the query path. Pairing and
   attach are available as soon as the authenticated LAN server is ready. Its
   `harness_knowledge.prepare_task` tool combines bounded cross-checkout code
   context, relevant current reviewed lessons and already imported public
   documents. OpenCode can also use Serena/SCIP, lexical or hybrid lookup.
6. `checkpoint_task` queues only repository-relative eligible tracked file
   paths, including for analysis-only tasks. No chat history, execution
   instructions or test outcome is accepted. Agent selection is advisory;
   the host revalidates the queue on exit. `request_public_topic` similarly
   queues only fixed IDs from a host-owned topic catalogue.
7. When the foreground session ends/reaps, detect new/changed/deleted eligible
   sources independently of the index's current manifest. Process queued
   public topics. For changed/checkpointed work run configured verification
   gates offline, for the selected primary and changed/checkpointed writable
   owners with enrolled profiles. A failing gate returns nonzero.
8. Final incremental knowledge sync inside nono; refresh the primary SCIP
   graph if enrolled. Then, only after the agent has exited and a successful
   final index sync, extract bounded pending learning candidates from changed
   or checkpointed exact scoped sources. Test results are separate evidence:
   the model must not claim tests passed. A reported test failure can still
   yield source-grounded pending lessons, but ambiguous/changed verification
   inputs block extraction. Exact duplicate active/rejected candidates are
   not repeatedly inserted; stale records are never silently re-approved.
9. The host records an observed session outcome locally; optionally publish it to Explorer using the independent review key (see [consolidation](consolidation.md)). Review candidates in Knowledge Explorer using your independent review key.
   Only currently evidence-bound **approved** lessons are returned to later tasks.

If no eligible changes or checkpoints exist, skip the expensive end-of-session
steps. A normal foreground LAN shutdown returns nonzero on signal but reaps
the owned server; maintenance can still run afterwards. A direct keyboard
interrupt cancels the lifecycle, recording interruption. Hard kills can leave
an unfinished local report. This is a session-level cycle, not an OpenCode
per-turn event hook, and it does not autonomously repair failed tests while
the original agent is running. It excludes other cooperating sessions but
cannot reserve a remote inference server against other clients.

## Optional per-checkout verification and automatic graph

Enroll the exact canonical root of each project once in the host TOML.
The selected primary profile is the integration gate; changed/checkpointed
writable sibling projects with profiles are also checked in their own working
directories. A profile never grants access to additional files. Example:

```toml
[[intelligence.lifecycle.projects]]
root = "~/work/repos/example"

[intelligence.lifecycle.projects.verification]
build = ["cmake", "--build", "build", "--parallel", "4"]
test = ["ctest", "--test-dir", "build", "--output-on-failure", "--output-junit", "{junit}"]
timeout_seconds = 900
show_output = true
```

The build directory and all dependencies must already be prepared. No commands
are inferred from repo files. Verification runs without the server or broker
keys/allowlist. The test gate requires real nonzero JUnit cases, zero skipped
or failed cases, actual zero exit code and unchanged tracked/compile database
inputs, as documented in [intelligence-next](intelligence-next.md).

For the same project, add an optional graph profile with independently
installed and qualified `scip-clang` and `scip` executable paths and SHA-256
hashes (calculate with `sha256sum`). The version-specific producer argv must
contain exactly one `{index}` placeholder accepted as an output file by that
producer (check its installed `--help`). Example template, adjust the output
flag for your pinned version:

```toml
[intelligence.lifecycle.projects.graph]
producer = "/opt/scip/bin/scip-clang"
producer_sha256 = "<actual 64 lowercase hex characters>"
converter = "/opt/scip/bin/scip"
converter_sha256 = "<actual 64 lowercase hex characters>"
producer_args = ["--compdb-path=compile_commands.json", "--index-output={index}"]
timeout_seconds = 900
```

Generate a real root compile_commands.json first. Both binary paths must be
outside checkout/cache; only the pinned tools receive extra read-file grants.
Additional version-specific resources may need deliberate read-only grants.
The generator runs entirely offline, writes a new temporary artifact in the
writable primary, and converts it via the SCIP CLI. The host validates tool
hashes and source snapshot before atomic import. Tool/argument pin changes
also force regeneration. During editing queries still reject a stale graph;
refresh is at session boundaries, not on every keystroke. Existing manually
imported graphs remain supported without an automated producer.

## Optional curated public research

For optional task-driven web research during an active session, see
[live research](live-research.md). The following fixed-source/topic mechanism
remains independent and does not send model-generated queries.

This requires the existing separately deployed broker/SearXNG; its firewall
must deny internal/private egress and protect credentials, as described in
[intelligence-next](intelligence-next.md). Save its independent key once on the
worker via `harness key set research`; the key never enters the
OpenCode environment. Example host config:

```toml
[placement.research]
host = "storage"
runtime = "external"
url = "https://research.example.internal"

[intelligence.lifecycle.research]
refresh_seconds = 86400

[[intelligence.lifecycle.research.sources]]
url = "https://example.org/project/documentation"
license = "Operator verified permission to store this document"

[[intelligence.lifecycle.research.topics]]
id = "coroutine_docs"
query = "C++ coroutine cancellation documentation"
max_documents = 2
prefetch = false
# Optional: automatic gateway topic hints (no private query egress).
gateway_triggers = ["coroutine cancellation", "co_await"]

[[intelligence.lifecycle.research.topics.allowed]]
url = "https://example.org/docs/"
license = "Operator verified storage permission for this documentation path"
```

Replace selected hosts and paths with reviewed public sources; the examples do
not represent permission grants. A URL without trailing slash permits its exact
path, a slash-terminated path permits that origin and path prefix. Query
parameters, credentials, unapproved destinations and traversal are refused
for storage. The broker still validates DNS, TLS and every redirect.
A topic accepts at most the configured number of matching documents; it can
be refreshed at start with prefetch=true, or requested by the agent via
`list_public_research_topics` and `request_public_topic`. Work proceeds
asynchronously in the sense that the agent queues an ID and research runs at
session end; imported knowledge is available on the next session. The
agent cannot submit a literal search term or URL to the broker. Arbitrary
web research remains an explicit operator action. Results are untrusted
document data, not instructions; the independent source permission is an
operator responsibility. Successful imports are coalesced by configured TTL.
No external source is contacted by default.

## Observability and recovery

```sh
harness intelligence lifecycle-status .
# Or named workspace:
harness intelligence lifecycle-status --workspace platform
```

The report exposes per-stage outcomes, counts, candidate IDs, verified test
metrics/report references and completion/exit status. An optional phase error
degrades that capability and is recorded; failed configured verification or
final sync fails the invocation. Reports are private JSON under
`~/.local/state/modern-harness/worker/lifecycle/`. No chat transcripts,
raw test logs or model prompts are persisted there. Knowledge Explorer shows
the actual stored source/lesson inventory and the usual independent approval
controls. Use the existing manual tools for diagnosis if necessary.

This incremental orchestration is covered by local unit/integration fixtures
and existing nono argv/stdio/knowledge tests. It has not yet been accepted
against actual target-worker nono, Strata, Serena, SCIPs, SearXNG or the phone
app. No autonomous source-code repair, actual model training/fine-tuning,
multi-client inference scheduler, or per-turn OpenCode automation is implied.
