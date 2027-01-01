# Project protocol & operations reference

[Docs](README.md) · [Quick project guide](project-operations.md) · [CLI](cli.md)

This reference preserves detailed protocol, isolation, telemetry, goal and recipe contracts. Use the concise project guide for routine work.

This release adds an ordinary, explicit project lifecycle. It is not a
benchmark mode, and no new inference scheduler is introduced. Existing
legacy knowledge is **not imported** into project generations. The project
CLI is implemented; actual nono/OpenCode/Android and Strata qualification on
the target worker remains required.

## Upgrade and enroll

1. Stop affected legacy agent sessions, index watchers and Funes maintenance.
   Export historical diagnostic reports and coordinate backups before any
   storage maintenance. No shared Docker volume is removed by this release.
2. Install the same Harness revision on the worker and the Compose owner.
   Set an independent strong project administrator key on both hosts using
   `harness key set project` (the same value, entered privately). Do not
   reuse API, review or gateway keys. This is a new optional deployment
   credential: old deployments can continue legacy operation without it.
3. Rebuild/recreate the Knowledge and Intelligence Gateway containers using
   the existing managed deployment procedure. Merely restarting an older
   image cannot add the new scoped endpoints. Inspect the deployment plan
   first; do not restart Strata unnecessarily. The project start checks
   exact server-side scope acknowledgement and refuses an old gateway.
4. On the placed agent worker, enroll a narrow existing directory. It can
   be empty and need not be a Git repository.

```sh
mkdir -p ./demo
harness project create demo --root ./demo
harness project start demo --lan
```

The first LAN project can reserve the configured default LAN port. For
additional simultaneous projects, explicitly reserve different ports:

```sh
harness project create second --root ./second --port 4098
harness project start second --lan
```

Run owners in separate terminals. Explicit ports are operator choices;
a collision fails instead of killing/adopting another listener. Existing
LAN bind, source-network and TLS rules apply. New projects do not undertake
shared infrastructure startup/shutdown. Use normal deployment commands
for that. Omit the project on start/status/attach only from an unambiguous
registered directory. `--read` and `--write` may enroll additional distinct
resources. Writable overlap with other projects is rejected.

```sh
harness project list
harness project status demo
harness project pair demo
harness project attach demo
harness project stop demo
harness project set-port demo 4099
```

A stop requests the owned process to stop using a Linux pidfd and a verified
process identity; wait until status is stopped. Ctrl+C is the foreground
alternative. If cleanup is uncertain, the owner receipt is preserved. After
manually establishing that the old nono/OpenCode/browser children and LAN
listeners have exited, explicitly use
`harness project recover demo --plan` then `--confirm`. This revokes the
stale server credential; it is not an orphan process killer.

The worker makes a distinct HOME/XDG/cache/state tree per generation and a
separate nono profile evaluation environment using the existing hardened
host profile. The recursive grants are application leaves (OpenCode,
OpenTUI and private runtime/temp directories); the current telemetry journal
receives an exact file grant. Never recursively grant the generation's agent
directory, HOME, or XDG_STATE_HOME: both HOME/.nono and XDG_STATE_HOME/nono
are native protected state roots, even if they do not yet exist. Legacy
state, native state and credential canaries fail closed. Existing project
paths and native audit discovery are unchanged. The configured host-installed
OpenCode executable is resolved before HOME relocation and receives a
read-file grant only for standalone, LAN and attached OpenCode execution,
without granting its installation directory or host HOME. Only
generated Harness tools and a presentation theme are imported from global
OpenCode config. Git-only graph/Serena functionality is not enabled for plain
folders; Git-specific verification recipes are rejected there. Idle-confirmed
host exit learning is deferred in project mode until there is an exclusive
maintenance coordinator; approved lessons, normal indexing, configured
research/retention, scoped memory and lifecycle reviews remain available.
Legacy work/agent names and roots that are enrolled use the project launcher;
legacy workspace writable overlaps are refused. Legacy operator inspection
commands still access only legacy storage, not project collections.

## Project-specific capabilities and Explorer

The project owner can narrow the approved deployment while the project is
stopped. The policy is stored in the project registry and included in its
configuration revision. Omitted values inherit the deployment policy; an
explicit true for an unavailable tool is rejected. Plain directories cannot
enable Git-only graph/Serena tools. No project policy can install arbitrary
tools, change the nono domain allowlist, redirect service URLs, or set credentials.
Approved tool aliases and public package sources may be narrowed as below.

Example owner-local `demo-tools.toml`:

```toml
code_graph = false
semantic_navigation = false
session_memory = true
public_research = true
live_research = true
deep_research = true
browser_check = true
notes = true
```

```sh
harness project capabilities demo
harness project capabilities demo --file demo-tools.toml
harness project start demo --lan
harness project explorer demo
```

The example requires Session Memory and deep research to be installed/enabled
in the trusted deployment. Other selectors: watch_files, task_context,
learning, lifecycle, visual_research and artifact_review. The browser check
also requires the separately approved local browser installation. This
command replaces the policy, not merges it. Changes to repository or public
knowledge access after enrollment require a generation reset. Per-session
grants deny disabled notes, learning and research operations at the API boundary.
OpenCode and nono continue to use the approved host configuration.

The Explorer command returns the existing Explorer URL and a short-lived
(15 minute) read-only key after a generation has been enrolled. Paste it
into the Explorer login; never send an admin or writer key to the browser.
It can coexist with the active writer, and only reads the project's sources,
fragments, notes, lessons and outcomes. This owner-inspection key can read
historical data from the same generation even if the corresponding agent
capability is now disabled. Logout revokes the viewer; reset/delete revokes all
viewers and writers. No key is placed into the URL or browser persistent storage.


## Approved developer tools and public packages

The trusted worker owner declares exact installed binaries and allowed package
sources in the canonical `harness.toml`, using actual installed paths:

```toml
[agent]
# Keep existing context, output, LAN settings, etc.
package_sources = ["npm", "pypi"]

[agent.tools]
node = "/usr/bin/nodejs"
npm = "/usr/bin/npm"
python3 = "/usr/bin/python3"
git = "/usr/bin/git"
cmake = "/usr/bin/cmake"
ninja = "/usr/bin/ninja"
```

All configured tools are inherited by project agents unless narrowed in the
owner project policy. Package sources are **disabled by default** for each
project, and must be approved at both levels. Add these keys to the existing
capability file (the CLI replaces the **whole** policy):

```toml
tools = ["node", "npm", "python3"]
package_sources = ["npm"]
```

```sh
harness project capabilities example --file project-tools.toml
harness project start example --lan
harness project telemetry example --component packages
```

The worker resolves the owner-selected binaries, refuses writable-by-others
or setuid/setgid files and paths in approved checkouts, managed caches or
private Harness state. It creates aliases in the read-only generated
configuration directory, prepends them to the agent PATH and grants only the
resolved files. For example, an explicit system node alias avoids a blocked
nvm executable. Existing approval of tool-specific read-only runtime
dependencies may still be necessary for wrappers/interpreters (e.g. npm's
installation files). No tools are installed automatically. Attach, offline
verification, browser capture and background maintenance do not receive
package IPC or the extra interactive tool grants.

The managed Knowledge MCP exposes `fetch_public_package(source, name, version,
filename?)` only with an active allowed broker. It accepts public npm names
and exact semver (or latest), or PyPI versions (or latest) and optionally an
exact wheel filename. PyPI source distributions and yanked wheels are
rejected; when there is no unique universal wheel, choose an exact filename
from the returned list. The resolved version and SHA-256 are returned even
when latest is requested, together with the local verified archive path.
Only registry HTTPS GETs to fixed npm/PyPI origins, no arbitrary URLs,
redirects, authentication, user cookies or environment proxies. npm uses
registry SHA-512 SRI; PyPI uses SHA-256 and size. The sandbox verifies the
SHA-256 again and caches the archive under the project generation's cache.
Limits: 64 valid protocol requests, 128 MiB received per owner session
(including metadata and rejected downloads), <=32 MiB per artifact, bounded
requests/responses and timeouts. No package is extracted or executed by
the trusted worker; transitive dependencies are not resolved automatically.
Native package managers run with offline and no-install-script/wheel-only
defaults, which are convenience defaults, **not** a substitute for kernel
sandboxing. For example, install a returned npm archive using
`npm install --offline --ignore-scripts /path/to/verified.tgz` (dependencies
must already be available), or a returned Python wheel using
`python3 -m pip install --no-index --no-deps --target ./vendor /path/to/verified.whl`.

A separate short-lived private Unix socket has exactly one connect-only
capability added to nono. It is not a generic proxy, shell, Docker/Podman
socket, or network grant. Package coordinates are public and sent externally;
do not include private names or secrets. Registry integrity confirms bytes
against registry metadata, not freedom from malicious package code. Project
telemetry links package broker spans to the originating managed MCP call,
records outcomes and duration without retaining raw coordinates. Real
installed nono, OpenCode, interpreter wrappers and registry network access
remain target-host acceptance gates. No server container change is needed
for the package broker itself.

## Logs and export

```sh
harness project logs demo --follow
harness project logs demo --component research --errors
harness project logs demo --stage bash --errors
harness project logs demo --trace <uuid>
harness project logs demo --conversation <uuid>
harness project telemetry demo
harness project telemetry demo --producer opencode_hook
harness project export demo --out demo-trace.zip
harness project export demo --format jsonl --out demo-events.jsonl
```

The owner-only generation store contains local lifecycle events and collected
gateway request/context/header/response spans, research search/fetch/model
HTTP operations, research counters, durable Knowledge API spans, and host-owned
OpenCode/nono/session-memory lifecycle boundaries, with project, generation,
session, trace and producer sequence. Gateway-initiated Knowledge operations
share the gateway request trace ID. Direct Knowledge tool requests get their
own trace under the same session. ZIP contains JSONL, a manifest,
hash, version/config metadata, validated aggregate gateway audit and coverage
limitations. There is no raw prompt, hidden reasoning, raw command/environment,
or credential export. The trusted worker pulls gateway spans every two seconds
while its model session is active, then performs a final pull and audit before
revocation. Each gateway registration has its own stream ID; repeated windows
are deduplicated and overwritten sequences are counted once. Logs/export work
during the session. If the gateway/worker crashes before a pull, spans may be
lost; the gateway ring is not a durable service-side journal. Knowledge writes a bounded generation-local journal and the owner collects
its session-filtered pages during the run and before revocation. Knowledge
retention warnings are generation-wide; exact per-session server retention
losses are not known. Existing Prometheus metrics remain global and low-cardinality.

### Internal tool telemetry

The project owner collects bounded, structured observations from:
- OpenCode V2 local plugin: actual tool start/end/error, timing, pseudonymous
  conversation/message/tool-call IDs, and model-request correlation for the
  Harness provider. Unknown tools have hashed names. See the [server plugin API](https://opencode.ai/docs/build/plugins/server/).
- Managed Knowledge, Code Graph, Funes and Serena MCP servers: actual
  invocation/result or protocol failure, including nested index, graph,
  memory, browser and verification operations. Trace/parent metadata follows
  scoped HTTP requests to Knowledge and research.
- Headless HTML capture: launch, navigation, each screenshot, WebGL probe and
  close, on the same timeline trace, including standalone browser-check.
- Native nono: supported project-local audit session event streams, sanitized
  event kinds, policy/network/capability decisions and command classifications.
  See [nono audit](https://www.nono.sh/docs/cli/features/audit).

`telemetry` groups outcomes and durations (p50/p95 when samples exist) by
producer, component, stage and operation. Do not add across layers to count
unique logical calls. MCP stdio does not currently carry OpenCode's tool-call
ID, so exact parentage across that boundary is unavailable. Native nono
sessions likewise have independent traces in the same project/session.

Only metadata is exported: no tool arguments/results, file contents, raw
URLs, command line, prompts or credentials. The local observation journal
is capped at 16 MiB per owner session, retained under the project generation
until reset/delete; native nono audit files are managed by nono and may
contain more sensitive details. The owner sanitizes them on import and does
not export their raw contents. No extra network or sandbox grants are added.
Sandbox observations are untrusted diagnostic evidence, not tamper-proof
audits; missing hooks, gaps, unclosed spans, unavailable audit schemas and
capacity limits are recorded explicitly. Interrupted means no observed
terminal event, not proven cancellation.

Actual OpenCode/nono integration and Chromium/WebGL qualification on the
target host remain acceptance gates. The tests exercise the plugin adapter,
actual managed MCP stdio, journal import and browser/audit fixtures, not a
real target installation. Native nono unmediated syscalls, cryptographic
audit integrity, SearXNG engine internals and native inference queues/KV
internals are not exhaustively observed. 

## Research and context quality

Project automatic retrieval considers five ranked candidates per scope, rejects
structural/unrelated text and ranks direct term hits ahead of path-only hits,
then injects at most three. This remains a lexical safeguard, not calibrated
semantic similarity. Live research samples at most ten broker results per search;
failed or duplicate downloads do not consume the usable-document quota.
Deep evidence requires term overlap in the actual extracted fragment and a
retained snapshot; the filter can miss synonym-only material. Initial search and
assessment are interleaved by topic to preserve completed evidence if a later
stage fails or times out. Independent critique and the existing shared search,
model-call and deadline budgets remain in force. New audit counts distinguish
fetch attempts, failures, duplicate/irrelevant/unretained results and usable
documents. No quality improvement on a target artifact has yet been established.

## Reset and delete

```sh
harness project reset demo --plan
harness project reset demo --confirm
harness project delete demo --plan
harness project delete demo --confirm
```

Export first if the evidence must survive reset. Both operations require
the local project owner to be inactive and no uncertain owner receipt.
Reset fences and revokes the old namespace, refuses deletion until in-flight
Knowledge HTTP operations drain, then deletes only matching Qdrant collections
(for all embedding revisions), the project's generation SQLite directory and
the local generation state. A failed operation is retryable; stale tokens
cannot reopen a retired generation. Reset keeps the UUID, source trees and
approved resources and advances generation. Delete removes registration,
never sources, model files or another project. Reusing the name creates a new
UUID. Backups and external exports are not erased; native Strata KV physical
invalidation is not established by this operation.

### Cold legacy migration

New project scopes never read legacy knowledge. The following explicit owner
maintenance commands coordinate the **server Knowledge** portion of migration:

```sh
harness project migration-plan
# Stop all legacy sessions, MCP clients, index watchers and direct DB writers first.
harness project migration-freeze --confirm
# Wait for active_requests=0 before proceeding.
harness project migration-backup --confirm
```

Freeze is durable across service restarts and fences legacy HTTP/MCP/Explorer
access, without blocking project-scoped requests, health or metrics. Backup
exports only exact generation-less `knowledge_v2_<12 hex>` collections
(configuration, point IDs, payloads, dense/sparse vectors), memory SQLite and
the transaction journal. It writes a private immutable-by-convention archive
under the Knowledge data volume's `legacy-backups-v1/legacy-<id>/`, with SHA-256
file hashes and SQLite integrity checks. Repeating backup in the same freeze
verifies and returns the existing manifest, not another archive. Neither
command deletes data or changes source files. Freeze does not fence direct
Qdrant/SQLite clients or detached MCP jobs, which the operator must stop.

Copy the entire archive onto independent protected storage before running:

```sh
harness project migration-restore-check --archive /path/to/copied/archive \
  --out /path/to/new/rehearsal --confirm
```

This builds a separate on-disk **embedded Qdrant** and SQLite copy, checking
counts, IDs, payloads, vectors (float rounding tolerance) and database hashes.
It is a logical restore rehearsal, not proof of production Qdrant shard/index
or performance recovery. Allow disk and memory capacity for the entire corpus.
The receipt explicitly says `production_restore_verified=false`. The output
must not already exist. On failure it may contain a partial restore, never
a success receipt. Worker-local OpenCode/Funes/graph/cache/report stores are
not part of this archive and require coordinated independent backup.

To explicitly abort before retirement: `harness project migration-thaw --confirm`.
This reopens legacy access, invalidates the current backup receipt, and retains
the archive. Physical legacy erasure is intentionally not exposed yet: production
restore and complete coordinated worker backup must be qualified first. Never
use a blanket volume or cache wipe. New scoped projects remain independent.


## Quality qualification

Project automatic context now rejects structural-only or lexically unrelated
fragments, including public references; manual search remains available.
An optional digest-pinned model tokenizer counts serialized JSON; the fallback
estimator is explicitly labeled. Neither is exact backend chat-template usage.
Configured context windows up to 1,048,576 tokens now pass through worker,
gateway and OpenCode, with independent transport and output budgets.
See [Long-context operation](long-context.md). Semantic thresholds are not
calibrated.
Measure relevance/recall and actual model usage; do not infer quality from
reference count alone.

A stopped project can run an offline timeline capture with a preinstalled
Playwright/Chromium and the existing hardened nono/Chromium sandboxes:

```sh
harness project browser-check demo --browser /usr/bin/chromium \
  --times-ms 0 4000 8000 12000 16000 20000
```

This uses a fixed browser virtual clock, local screenshots and digest manifest,
checking resource/script faults and recording WebGL availability. The command
does not bypass sandbox errors, install a browser or assert loop/gait/physics
correctness. Compare two runs and use independent scene invariants. The local
vision review protocol still limits transmitted views to three. A successful native Chromium launch must be qualified on the target installation; development tests do not establish it.

## Inference diagnostics (explicit idle maintenance only)

On the inference owner, using the existing running Strata instance:

```sh
harness inference capacity
harness inference queue-check --idle-confirmed --concurrency 4 --out strata-queue.json
```

The queue check sends one baseline, four concurrent HTTP streaming requests
and one recovery request. It records HTTP outcomes, headers, first-token
and completion times; it does not establish FIFO fairness, native queue
wait or batching. Compare to installed Strata's native diagnostics as
described in [Strata concurrency](strata-concurrency.md).

An opt-in long-context synthetic nonce-recall check supports an explicitly
selected byte workload or a local tokenizer-sized workload:

```sh
harness inference context-check --idle-confirmed --input-bytes 64000 --out context-check.json
```

`capacity` reports owner declaration and explicit direct model metadata;
neither is a native capacity proof. Increase workloads only during approved
idle maintenance. See [Long-context operation](long-context.md) for tokenizer,
timeout and configuration examples. Actual Strata scheduling and physical
KV isolation remain deferred; native million-token capability and real
OpenCode compaction behavior are not yet qualified.

## Goal-oriented project execution (opt-in)

For HTML tasks with visible quality requirements, add `adaptive_visual = true` alongside `goal_workflow = true` and `browser_check = true`. The client chooses capture plans dynamically instead of enrolling project-specific filenames/times; an approved Chromium and the configured multimodal coding alias are required. Run `harness project qualify demo --vision --idle-confirmed` first. See [adaptive visual loop](vision.md#3-adaptive-visual-loop-recommended-for-changing-html-artifacts) for snapshot limits, review semantics and security boundaries.

This works with ordinary managed OpenCode projects, not a separate benchmark
mode. Opt in by adding the following to the existing owner project capability
file (the capability command replaces the entire file; retain all other
desired selections):

```toml
goal_workflow = true
```

With the project stopped, apply the policy and optionally define its objective
explicitly. Supply the actual user requirements (UTF-8, max 4000 characters).

```sh
harness project capabilities demo --file project-tools.toml
harness project goal demo --file objective.txt
harness project start demo --lan
```

An explicit objective is preferred. Otherwise the first eligible substantial
text prompt (100–4000 characters, a tool-capable model request) may establish a
goal. This is a conservative heuristic, not reliable task classification;
the local model can mark automatic objectives inapplicable. Title generation,
structured responses, short messages and obvious credential strings are not
used for automatic goal enrollment. The owner's explicit goal is never
automatically replaced or dismissed. While stopped, use
`harness project goal demo --file objective.txt --replace` to replace it.

The objective (which can include private task requirements) and its bounded
revision history are stored on the trusted Knowledge server inside the
project generation. This opt-in persists the task text beyond OpenCode
compaction. Do not put credentials in the objective or progress observations.
Raw objective/progress text is not included in exported telemetry. Reset/delete
purges the goal database with that generation; replacing a goal does not
purge its bounded revision history.

The existing inference route drafts a concrete vision, explicit acceptance
criteria and ordered milestones, then a separate critique checks the proposal.
Both use the project's selected local model sequentially. There is no new
scheduler, external model or sandbox permission. At most two qualification
calls per request, four per objective, bounded by the configured context and
output (at most 8192 output tokens per qualification call) and up to 600 seconds
of added request preparation time (at most 300 seconds per call, also limited
by the configured inference timeout). The existing live-research budget applies
separately. Only material public knowledge gaps get one automatic targeted
research round if enabled; additional public research remains explicit via MCP.
Retrieved evidence is not verification. If qualification fails, ordinary
agent work remains available and missing qualification stays visible.

The worker provides goal_status and goal_progress when enabled. The current
objective, milestone, critique, public evidence and relevant review status
receive context priority before ordinary RAG. The agent reports concrete
observations and a next corrective action, and may reopen a prior milestone;
later progress has to be reported again. There are at most three reports per
milestone. A reported milestone is not proof of quality. Exhaustion, blocked
work and unqualified plans are explicit states, never success.

Inspect status and metadata-only revision history while working:

```sh
harness project goal demo
harness project goal demo --history
harness project logs demo --component goal
harness project telemetry demo
```

Use the existing host-configured verification recipe, enrolled visual review
and/or offline browser timeline. Completed host-observed receipts are attached
to the goal after the writer session ends or the owner runs browser-check.
A local browser capture checks rendering; a visual model review assesses only
observed appearance; a test receipt applies to the actual configured checks.
None automatically accepts a criterion. For explicit owner review of a
particular criterion, stop the project and create a local JSON file:

```json
{"criterion":"C1","outcome":"accepted","observation":"Compared rendered side views against the specified proportions."}
```

```sh
harness project goal demo --review-file review.json
```

Use the actual criterion ID from goal status and `rejected` or `unverified` if
appropriate. The state reaches owner_accepted only when all required criteria
are explicitly accepted after all milestones were reported. Owner decisions
are not independent signed attestations. Further progress or new evidence
invalidates existing reviews.

Deploy the matching new Knowledge and Intelligence Gateway revision on their
owner host, and update the worker's installed Harness package before enabling
this capability. An old gateway is rejected when it does not acknowledge the
requested capability. Existing projects default off; no mandatory reset,
migration, or additional runtime install is needed for enabling the workflow.
Actual local Strata generation quality, OpenCode tool behavior, secure browser
launch, multimodal support and comparative artifact quality remain target-host
qualification; mock inference and API tests do not establish these properties.

### Measurements during implementation (optional)

Owners can enroll up to three concrete checks while a project is stopped.
These are ordinary project operations, not a benchmark mode. Select the
usual `goal_workflow` capability and approve the required tool aliases;
for browser checks also enable `browser_check` and approve `chromium`.
For example, the following local policy measures a self-contained HTML
animation at a fixed viewport and selected times:

```toml
[[recipes]]
id = "render"
kind = "browser"
phase = "milestone"
methods = ["functional", "visual"]
inputs = ["index.html"]
entry = "index.html"
times_ms = [0, 4000, 8000, 12000, 16000, 20000]
timeout_seconds = 120
require_webgl = true
max_loop_mae = 0.015
min_motion_fraction = 0.01
```

The pixel thresholds are illustrative, not validated acceptance thresholds.
The normalized RGB mean absolute error compares the first and last image;
motion measures the largest fraction of pixels changed by more than 8/255
in any RGB channel at an interior sample. Neither metric proves correct
animation, anatomy, collision handling, or perceptual quality. The selected
time samples and file list must reflect the actual task. A passing check
only covers the enrolled inputs; list all relevant local dependencies.

A second recipe can run a fixed owner-approved executable with explicit
arguments. Here the owner supplies a script that accepts a fresh JUnit output
path; adapt it to the real project and its available tools:

```toml
[[recipes]]
id = "unit"
kind = "command"
methods = ["functional"]
inputs = ["test_scene.py", "index.html"]
tool = "python3"
args = ["test_scene.py", "{junit}"]
junit = true
timeout_seconds = 30
```

Store the chosen recipes outside Git, e.g. `project-checks.local.toml`:

```sh
harness project checks demo --file project-checks.local.toml
harness project checks demo
harness project start demo --lan
# To remove the enrolled policy, stop the project first:
harness project checks demo --clear
```

The owner defines the fixed recipes and exact approved tool aliases; the agent
cannot choose arbitrary argv or add sandbox grants through this interface. The
local policy is copied into the managed MCP's runtime; only descriptors and
recipe digests are sent to Knowledge/Gateway. Do not put credentials in the
recipe. Commands execute inside the existing sandbox with a clean environment,
not on a privileged host; their project code can still use existing filesystem
and network grants. Browser capture uses its native sandbox and local-file
request policy; no download or `--no-sandbox` fallback is added.

When `goal_progress` reports an actionable milestone, the worker reserves an
actual check run and executes all matching `milestone` recipes. Use
`phase = "final"` to run a recipe only at the last milestone. At that last
milestone all enrolled recipes run again. Passing observations require an
unchanged digest of the listed inputs; failures lead to revision, incomplete
measurements to a blocker, neither advances the milestone. If no recipe
matches an intermediate milestone, normal advisory reporting still applies.
`goal_checks_status`, `harness project goal NAME`, and goal telemetry expose
bounded results and static failure reasons; transient screenshot/output data
is not kept in the goal store. Use the existing host browser-check for retained
captures. The check envelope is at most 180 seconds per recipe, 240 seconds
combined configured execution time, 24 reservations per objective, eight
recent runs retained, and the existing three progress attempts per milestone.

These are sandbox-reported observations, not tamper-proof host receipts or
owner acceptance; an agent with project write access can change project tests.
Keep independent acceptance criteria and host verification separate. Long
synchronous MCP check invocations, the actual OpenCode/nono browser path,
and model-driven improvement still require target-host acceptance. Deploy
matching worker, Knowledge and Intelligence Gateway revisions before use.

### Criterion-level semantic artifact review (optional)

Add **one** `semantic` recipe to the same owner-local check policy if the
artifact's meaning, design or visible quality needs assessment. It is an
ordinary project capability, independent of public research and the previous
research-backed visual review workflow. It uses the existing local inference
route, not a cloud evaluator or a second agent runtime. Enable `goal_workflow`
and enroll the recipe while stopped. For text/source/document inspection:

```toml
[[recipes]]
id = "meaning"
kind = "semantic"
methods = ["inspection"]
inputs = ["report.md"]
text_inputs = ["report.md"]
timeout_seconds = 120
```

The selected project model reviews complete UTF-8 files, at most four and
24,000 bytes combined. `text_inputs` must be a subset of `inputs` (which also
binds the snapshot to additional enrolled dependencies). Oversized, missing or
unreadable inputs block the check; there is no silent truncation or arbitrary
agent-selected file access. Enroll only artifacts appropriate for transmission
to the trusted local inference host; obvious credential patterns are refused,
but this is not comprehensive DLP.

For an HTML scene, instead enroll a semantic screenshot recipe, for example:

```toml
[[recipes]]
id = "appearance"
kind = "semantic"
methods = ["visual"]
phase = "milestone"
inputs = ["index.html"]
entry = "index.html"
times_ms = [4000, 10000, 16000]
vision_alias = "vision"
timeout_seconds = 150
```

This requires `browser_check = true`, owner-approved `chromium`, and an
explicit local multimodal model alias configured in the Gateway's existing
allowed model list (`HARNESS_INTELLIGENCE_MODELS`) and inference routing.
`vision` is an example alias, not an installed model or proof of vision support.
Text-only projects require no Chromium or vision model; a text-only recipe
cannot declare the visual method. Optional `text_inputs` on a visual recipe
supply additional enrolled textual evidence. Both variants use the ordinary
project checks CLI above; keep the combined configured time of all recipes
at most 240 seconds. `phase = "final"` is available for final-only review.

The managed MCP gathers actual enrolled artifacts; captures use the same
native-sandbox deterministic HTML renderer, local-file policy and fresh
manifest checks as numerical tests. The trusted Gateway receives the original
objective, qualified vision, exact required criterion IDs, bounded public
research excerpts, and current artifact evidence (ordinal text/view IDs, no
absolute file paths). It calls the configured local model separately from the
implementation turn and validates a structured finding for every selected
criterion. `supported`, `revise`, and `unobservable` are advisory verdicts;
findings include evidence references, observations and targeted corrections.
An optimistic decision requires a second skeptical inference call on the same
evidence without access to the first verdict; a negative first decision is not overwritten by an optimistic critic.
Unknown IDs, truncated results, missing required criteria, unsupported image
references and inference failure cannot pass the review. The final milestone
reviews all required criteria matched by the enrolled semantic methods, not
just that milestone's criteria. Objective tests and independent acceptance
remain necessary, particularly for runtime behavior, anatomy, physics and
performance. Static screenshots or code alone cannot establish those properties.

Review reservations are bound to project generation, writer, current check run,
exact snapshot and evidence digests. The Gateway authenticates its review
mutations to Knowledge with a domain-separated MAC using the existing shared
service key; a scoped agent token alone cannot submit a positive reviewer
receipt. This is not a trusted capture attestation: an agent with project write
access can manipulate artifacts or submitted evidence. It does not create an
owner approval. Up to 24 model calls are reserved per objective (two charged per
review, even when the first finds a defect); each model call is capped at 8192
output tokens and the configured scope/budget. The recipe's time limits and
existing check/attempt budgets also apply. Repeating the same negative review
without changed evidence or snapshot is refused. Later file mutations invalidate
passing observations. Detailed findings remain in the two most recent runs and
bounded revision history, while event traces contain only stage/outcome/count/
duration metadata; original screenshots and file bytes are transient and not
indexed or sent to public research. Bounded findings are private project data
and could contain task-specific details echoed by the model.

`goal_progress` runs the applicable review, records a criterion-linked correction
or identifies the missing observation and blocks progress until corrected.
`goal_checks_status` maps ordinal evidence IDs to project-relative paths or frame
times and displays the recent decisions. `harness project goal NAME`,
`harness project goal NAME --history`, and `harness project telemetry NAME`
retain the review outcomes and correlated stages. No arbitrary model command is
executed. Deploy matching Knowledge, Intelligence Gateway and worker revisions;
actual OpenCode MCP timeouts, browser/nono compatibility, vision-model support,
semantic accuracy and measured improvement on the target remain open.

## Repository privacy

Keep real owner-specific hostnames, LAN addresses, account names, workstation
paths, keys, deployment files, captured session logs and generated state
outside Git. Use reserved example names (e.g. `storage.example.internal`),
synthetic network fixtures, home-relative paths and XDG/owner configuration.
Do not add real values to examples, test fixtures, commit messages, or even
privacy denylist patterns. Actual owner policy files can use an ignored
`*.local.toml` filename. A repository hygiene test runs in the regular test
suite and reports only file locations/categories for common private literals.
This is a defense-in-depth heuristic, not a guarantee of secret detection;
review the diff before publishing and keep credentials outside the checkout.

### Practical qualification on the actual installation

Stop the selected project normally before starting these checks. No
project reset, knowledge deletion, policy broadening, or benchmark mode is
required.

On both deployment owners:

```sh
harness deploy doctor
```

For managed Prometheus, inspect `prometheus_scrapes`: the API's actual active
targets must match every expected job and URL, with an up health state. A
reachable process with missing/down targets does not pass. This does not
verify the Grafana dashboard's data source or queries; inspect those separately.

On the worker (with the approved project toolchain):

```sh
harness project qualify demo
harness project qualify demo --packages
harness project browser-check demo --browser /path/to/approved/chromium --times-ms 0 4000 8000 12000 16000 19999
harness inference vision-check --alias vision --idle-confirmed
```

Choose the first command for connectivity only, or the second to also test the
broker; the latter requires at least one package source approved by worker and
project. Qualification uses the normal project generation lease, credentials,
real nono IPC and private-file denial canaries, scoped Gateway model listing,
Knowledge/MCP stdio protocol, and exact owner-approved tool version invocations.
It verifies a small pinned public npm archive and/or PyPI wheel through the
actual package broker and project cache; there is no install or execution of
downloaded packages. No OpenCode conversation, knowledge learning, model
generation or browser is started by this command. The returned qualification
session requires MCP-to-Knowledge and, when selected, MCP-to-package-owner
trace/parent-span correlation, actual observed nono audit records and gap-free
known telemetry. Missing observations or a failed check yield nonzero status;
no claim is made about hidden internals or OpenCode hook coverage.
The package step accesses only registry coordinates, never project text.

Use the reported qualification and browser session UUIDs to inspect or export:

```sh
harness project telemetry demo --session SESSION_UUID
harness project export demo --session SESSION_UUID --out events.zip
```

The browser check uses actual Chromium with native sandboxing plus nono and
fresh timed frames, not a stub or a no-sandbox fallback. To check the actual
semantic quality of real project screenshots, enroll the visual semantic recipe
above and use the normal goal workflow:

```sh
harness project checks demo --file project-checks.toml
harness project start demo --lan
```

The semantic model must identify criterion-specific problems from actual
screenshots; it is not sufficient to correctly identify shapes in a probe.
Review findings, correction runs and final regression, along with independent
owner acceptance. A normal project session is also needed to exercise coding
generation, OpenCode hooks, LAN/Android and (if applicable) web research.
Native performance and KV-cache isolation remain deferred.
