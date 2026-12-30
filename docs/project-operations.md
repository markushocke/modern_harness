# Project-scoped operation (first implementation)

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
harness project create giraffe --root ./giraffe
harness project start giraffe --lan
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
harness project status giraffe
harness project pair giraffe
harness project attach giraffe
harness project stop giraffe
harness project set-port giraffe 4099
```

A stop requests the owned process to stop using a Linux pidfd and a verified
process identity; wait until status is stopped. Ctrl+C is the foreground
alternative. If cleanup is uncertain, the owner receipt is preserved. After
manually establishing that the old nono/OpenCode/browser children and LAN
listeners have exited, explicitly use
`harness project recover giraffe --plan` then `--confirm`. This revokes the
stale server credential; it is not an orphan process killer.

The worker makes a distinct HOME/XDG/cache/state tree per generation and a
separate nono profile evaluation environment using the existing hardened
host profile. Legacy state and credential canaries fail closed. Only
generated Harness tools and a presentation theme are imported from global
OpenCode config. Git-only graph/Serena functionality is not enabled for plain
folders; Git-specific verification recipes are rejected there. Idle-confirmed
host exit learning is deferred in project mode until there is an exclusive
maintenance coordinator; approved lessons, normal indexing, configured
research/retention, scoped memory and lifecycle reviews remain available.
Legacy work/agent names and roots that are enrolled use the project launcher;
legacy workspace writable overlaps are refused. Legacy operator inspection
commands still access only legacy storage, not project collections.

## Logs and export

```sh
harness project logs giraffe --follow
harness project logs giraffe --component research --errors
harness project export giraffe --out giraffe-trace.zip
harness project export giraffe --format jsonl --out giraffe-events.jsonl
```

The owner-only generation store contains local lifecycle events and collected
gateway request/context/header/response/explicit research spans, with project,
generation, session, trace and producer sequence. ZIP contains JSONL, a manifest,
hash, version/config metadata, validated aggregate gateway audit and coverage
limitations. There is no raw prompt, hidden reasoning, raw command/environment,
or credential export. Gateway spans are bounded in memory and collected at
session exit before revocation, so live logs currently primarily show local
lifecycle progress. A crashed/uncollected gateway may leave gaps. Project
Explorer integration, continuous remote delivery, detailed fetch/tool/nono
span collection and true per-request native queue metrics are not complete.
Existing Prometheus metrics continue to be global and low-cardinality.

## Reset and delete

```sh
harness project reset giraffe --plan
harness project reset giraffe --confirm
harness project delete giraffe --plan
harness project delete giraffe --confirm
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

`harness project migration-plan` reports the legacy collection inventory
and SQLite/journal presence; it does not delete anything. New project tokens
have no access to legacy data, even when repository IDs or public source IDs
coincide. Physical cleanup of pre-project global data requires a separately
coordinated backup, restore rehearsal and explicit host maintenance. Inventory
the legacy Qdrant collections and their snapshots, SQLite/journal, Funes,
OpenCode stores, graph/cache and reports; stop all legacy writers before
backup, snapshot and copy to independent protected storage; restore into an
isolated test deployment, check counts, notes/lessons and exact source
digests. Only then retire the legacy deployment data. This implementation
intentionally does **not** automate blanket legacy erasure or claim that a
backup was verified. The legacy API remains usable by authorized operators.

## Quality qualification

Project automatic context now rejects structural-only or lexically unrelated
fragments, including public references; manual search remains available.
A bounded token estimator separates request-body byte limits from the model
context reserve. It is not a backend tokenizer or calibrated semantic threshold.
Measure relevance/recall and actual model usage; do not infer quality from
reference count alone.

A stopped project can run an offline timeline capture with a preinstalled
Playwright/Chromium and the existing hardened nono/Chromium sandboxes:

```sh
harness project browser-check giraffe --browser /usr/bin/chromium \
  --times-ms 0 4000 8000 12000 16000 20000
```

This uses a fixed browser virtual clock, local screenshots and digest manifest,
checking resource/script faults and recording WebGL availability. The command
does not bypass sandbox errors, install a browser or assert loop/gait/physics
correctness. Compare two runs and use independent scene invariants. The local
vision review protocol still limits transmitted views to three. An actual
Chromium launch could not be completed in the development environment
(the installed wrapper lacked its browser executable).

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

An opt-in long-context synthetic nonce-recall check uses an explicitly
selected **byte** workload, and reports backend prompt token counts if
available, not an assumed context size:

```sh
harness inference context-check --idle-confirmed --input-bytes 64000 --out context-check.json
```

Increase the workload only in approved idle maintenance with appropriate
memory monitoring. These tests can displace KV cache. No model/profile
or capacity change, model download, or assertion of million-token capability
or physical KV isolation is made. P7 actual target acceptance and P8 alternate
backend / long context / KV qualification remain open.
