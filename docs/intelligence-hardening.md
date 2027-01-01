# Reliable indexing, review and measured coding (I)

[Docs](README.md) · [Qualification](qualification.md) · [Consolidation](consolidation.md)

| Problem | Mechanism | Evidence |
| --- | --- | --- |
| Stale indexed files | Source replacement and reconciliation | Visible generation, digest and fragment counts |
| Conflicting findings | Candidate review | Explicit review state |
| Weak outcome | Measured coding checks | Comparisons against real task criteria |

The implementation is not itself proof of a quality improvement on a target task.

These extend the existing E/G lifecycle; no new services or config files are
required for normal operation.

## I1: source replacement and automatic reconciliation

An owned debounced filesystem watcher runs during managed terminal/LAN
OpenCode when `intelligence.auto_index` and `intelligence.watch_files` are true
(defaults follow the existing startup indexing setting). It observes only
approved checkout roots, filters non-indexable paths and calls the existing
serialized reconciliation rather than introducing a second write path.
Startup, on-demand and lifecycle-end reconciliation remain authoritative;
ignored files, a lost notification or an interrupted watcher do not create a
new source of truth.

The owning Knowledge process stages each source in a UUID generation in
Qdrant. Its durable SQLite journal excludes that generation until all writes
are acknowledged and the exact fragment count is verified. One SQLite
commit switches visibility; old records remain excluded until acknowledged
cleanup succeeds. Recovery of interrupted staging/cleanup is idempotent.
A delete is the same empty-generation transaction. Hybrid/symbol search,
inventory, inspection and lesson evidence validation use the same visible
generation. Legacy unversioned points remain readable.

Operate one Knowledge writer process. Keep the journal
(`MEMORY_DB` with suffix `.source-journal.db`) alongside its SQLite volume and
back up/restore it consistently with Qdrant and lessons. Do not drop the
journal during a pending transaction. This is atomic **per source**, not an
atomic snapshot across the full workspace or independently writing servers.

## I2: explicit conflicts and review

The Explorer shows source/origin/digest counts and support, contradiction
and qualification roles, not an invented confidence score. Multiple host
origins/digests cannot establish publisher independence or truth.

An unresolved contradiction blocks approval. From Explorer, open “Resolve contradictory evidence” on a pending conflicted
candidate, or use the CLI below. An independent reviewer can
create a corrected pending candidate by revising the claim, attaching a
rationale and retaining **every** original fragment identity (source, line,
offset, digest) while classifying their relation to the revised claim.
`qualifies` retains contextual/opposing evidence and is not counted as
additional support. The original is rejected atomically with insertion of
the revision; the new claim still needs separate explicit approval.

```sh
harness knowledge resolve 42 resolution.json
harness knowledge review 43 approved
```

Use the actual candidate numbers; the first command returns the new ID.
Copy the original evidence identities from the candidate detail into the
resolution file, assign `supports` or `qualifies`, and write a non-empty
revised claim and rationale. Only currently indexed evidence is accepted;
stale evidence blocks resolution/approval. See the candidate and linked
revision in Explorer. This is review-assisted, not automatic arbitration
or a global contradiction detector.

## I3: compare actual coding results

Run with the same local model idle, on the same golden task inputs and
gateway. The baseline uses the ordinary model credential; Harness uses the
scoped intelligence credential. Identical request bodies, alternating order
and explicit output/token limits control the comparison. The gateway may
enrich the scoped request; each returned replacement is evaluated by the
same operator-selected offline verification on a **fresh disposable copy**
of the fixture. The original approved checkout and fixture are not edited.
The test gate requires fresh JUnit with positive case count, no skips,
failures/errors, and optional actual build success. No generated shell
commands run. Use trusted tests and fixtures, including an independently
defined oracle; a green test is not a proof of implementation correctness.

Example manifest next to a real `fixtures/cancel/` directory:

```json
[
  {
    "id":"cancel",
    "query":"Fix the cancellation contract in the target.",
    "fixture":"fixtures/cancel",
    "files":["target.py","test_target.py"],
    "target":"target.py",
    "verification":{
      "test":["python3","-m","pytest","test_target.py","--junitxml","{junit}"],
      "timeout_seconds":60
    }
  }
]
```

```sh
harness intelligence benchmark-code --workspace example \
  --cases coding-gold.json --repetitions 3 --max-tokens 2048 --idle-confirmed
```

Uses the existing nono offline verification boundary; the selected
interpreter/build tools/tests must already be locally available. No package
installation or network from verification. Results contain per-variant
success counts, test counts, elapsed/generation times, context outcome and
fixture digest, not raw model outputs or task prompts. The original selection
is fingerprinted before and after. This is a controlled single-file benchmark
of gateway context utility, not a full agent/tool-loop benchmark. Target
hardware gold cases, repeated real model runs and an acceptable improvement
are deployment acceptance gates; no quality percentage is assumed.
