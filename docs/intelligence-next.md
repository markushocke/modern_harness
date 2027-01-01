# Code intelligence — second integration increment

[Docs](README.md) · [Managed tools](managed-intelligence-tools.md) · [Project operations](project-operations.md)

**Integration reference.** Prefer declared tool versions and owner-side deployment over manual installation. These diagnostic paths explain the earlier integration increment.

```mermaid
flowchart LR
    C["Compilation database"] --> G["SCIP / language server"]
    G --> K["Knowledge navigation"]
    P["Public evidence"] --> K
    K --> R["Review & retrieval"]
```

**Automation:** [Managed knowledge lifecycle](knowledge-lifecycle.md) connects these manual capabilities to the opt-in worker session; the commands below remain useful for diagnostics.

All new capabilities remain opt-in. The worker's nono policy is unchanged:
no public Internet grants, no agent-side dependency installation, and no
privileged host IPC. The default agent can continue to use existing server
knowledge endpoints until the server is updated. This is an integration
increment, not the K1–K7 release acceptance.

## K1/K7: explicit host installation

On the worker, with the harness package upgraded from the branch, install uv
and clangd 18 through your normal trusted host package management. Generate
the real compilation database for the selected C++ project; if necessary
create a symlink to it within the approved checkout. Then:

```sh
harness intelligence setup /path/to/checkout --prepare-project --clangd /usr/bin/clangd-18
harness intelligence status /path/to/checkout
harness agent /path/to/checkout --check
```

For a named workspace use --workspace ALIAS instead of the positional checkout path. By default
setup installs Serena 2.1.0 into a unique private versioned venv under
~/.local/share/modern-harness/tools/serena. It records an exact transitive
requirements lock with artifact hashes, installed dependency fingerprint,
entrypoint/clangd hashes and manifest; source distributions may still use
separately resolved build requirements. Review the lock and package trust.
The first installation needs package-network access on the host. Runtime
uses only the three filtered navigation tools in LSP/tools mode; no dashboard,
onboarding or memory mode. Setup preserves TOML comments, updates the
worker configuration only after validation, and never overwrites an existing
project config. --install-only leaves the worker config unchanged.
Use real C++ definitions/references and bad-pin/IPC/offline checks for
acceptance, not just a successful setup. Keep the prior venv and harness.toml
backup for rollback; remove old venvs only after they are no longer selected.
The package itself was installed in a scratch executor; real C++ navigation
inside the target worker remains unqualified.

## K2/K3: compiler-produced SCIP, refresh and retrieval

In harness.toml:

```toml
[intelligence]
auto_index = true
task_context = true
refresh_interval_seconds = 60
code_graph = true
learning = true
public_research = true
```

Set only the flags ready for use. Refresh is query-triggered, coalesced with
a process lock, and measured since the last successful refresh. It is not a
background file watcher; changed-source ingestion still uses the shared
incremental manifest. A failed refresh fails the requesting tool.

SCIP is **imported from a separately installed, trusted index producer**.
Capture the snapshot before generating the index, run the qualified
scip-clang version against the actual compile commands in a quiescent tree,
then convert its output using the official SCIP CLI:

```sh
harness intelligence graph-snapshot /path/to/checkout > /tmp/graph-snapshot.json
# Run scip-clang with its version-specific compilation database arguments.
scip print --json index.scip > /tmp/index.scip.json
harness intelligence graph-import /path/to/checkout --index /tmp/index.scip.json --snapshot /tmp/graph-snapshot.json
harness intelligence graph-status /path/to/checkout
```

The importer scopes tracked primary documents, stores local symbol IDs by
document, and accepts only explicit SCIP relationships. Occurrences are not
a call graph. It validates the approved tracked-file and root compile database
snapshot at import and before queries; stale results are refused. External
headers/toolchain changes and transient edits reverted during indexing are
not covered. For those changes regenerate explicitly. Import limits include
50,000 tracked files, 512 MiB input, 128 MiB JSON and one million rows. Cache
is local SQLite; never copy it across different checkout identities. Enable
code_dependency_graph only after verifying the compiler-produced output;
CGC/CBM comparison, graph links in Explorer and actual scip-clang acceptance
are still pending.

## K4: public research

See [optional dynamic live research](live-research.md) for the later implementation; this section describes the original separate broker and manual ingest.

Place the research service in its **separate** generated Compose project ([deployment](deployment.md)), with dedicated
network/firewall rules, independent HARNESS_RESEARCH_KEY (at least 16 characters)
and trusted SEARXNG_URL. JSON-enabled SearXNG can now be provisioned by the
same deployment or supplied as an external URL (see live-research.md). Bind broker to loopback by default; if remote, secure
transport independently. Never give it checkout volumes or the Harness key;
egress firewall must also prohibit internal networks/metadata and account for
DNS, IPv6 and NAT policy. The broker validates every DNS answer and redirect,
pins the connection to a public address while checking hostname TLS, and
bounds input, bytes, types and extracted text. DNS resolution itself depends on
host resolver timeout. It supports text/plain and HTML text extraction only;
there is no generic crawler, browser or Docling conversion.

Outside nono, an operator can use:

```sh
harness research search "C++ coroutine cancellation"
harness research fetch https://example.org/documentation > /tmp/document.json
# Inspect text and source licensing before storing.
harness research ingest /tmp/document.json --license "Operator verified storage permission"
```

Configure HARNESS_RESEARCH_URL and independent HARNESS_RESEARCH_KEY on the
operator side, or pass --broker and enter the key at the prompt. Ingest uses
the existing authenticated HARNESS_URL / HARNESS_API_KEY to store in the
separate Public research scope, with URL, time, digests and license note.
The operator is responsible for trust and permissions; digests establish
content identity, not truth or signed provenance. The optional
harness_knowledge.search_public_research tool only searches imported
documents, never contacts the broker. The broker and real SearXNG still
require deployment/egress acceptance. No automatic public search from agents.

## K5: evidence-bound local learning

Rebuild the server-side Knowledge service from this branch. Configure an independent
HARNESS_REVIEW_KEY (at least 16 characters, different from HARNESS_API_KEY)
on the knowledge host using `harness key set review`; use `harness deploy apply --install` to update its deployment. Do not copy the review key
into the worker agent environment. Explorer asks for the review key on
approval/rejection; the CLI prompts unless set by the human operator.
Without this configured, review fails closed.

After an explicit idle checkpoint (stop other inference work) and source sync:

```sh
harness intelligence learn /path/to/checkout --query "RPC cancellation and ownership" --idle-confirmed
harness intelligence learn /path/to/checkout --query "RPC cancellation and ownership" --idle-confirmed --store
harness knowledge lessons --repository-id CHECKOUT_ID
harness knowledge review 1 approved
```

The configured coding model receives bounded scoped indexed excerpts and
opaque evidence IDs, no tool catalogue. Invalid, truncated, out-of-scope
output is refused. Default is dry-run: --store adds pending candidates only,
possibly a subset if a later persistence request fails. An operator reviews
each candidate and can retrieve approved/current evidence with approved_lessons.
This checks exact stored evidence, not truth or passing tests. The local
learning lock prevents competing extraction runs on the same worker but is not
a distributed inference scheduler. Real model quality/Strata acceptance is
pending.

## K6/K7 acceptance remains

Use the existing benchmark-context gold cases for retrieval comparisons.
The explicit offline build/test evidence gate is described below. Repeated fixed coding tasks, compiler/navigation benchmark, visual feedback and complete target-machine performance and security acceptance remain open.
Keep backups of the knowledge Qdrant storage, memory SQLite (including lessons),
worker config, review secret and retained tool installation/lock. Recreate
graph cache from the indexed checkout. The research broker has no persistent
knowledge store of its own.

The existing knowledge REST credential remains a single-tenant read/write
trust boundary. The public research MCP is read-only, but the server does not
enforce per-repository ACLs or authenticate imported document provenance.
The independent review credential authorizes review transitions, not complete
isolation against an already compromised knowledge credential. Use only a
trusted worker and treat all retrieved text as untrusted.

## K6: offline build and test evidence

Create a private operator-owned JSON specification, for example
`verification.json` for a prepared CMake build directory:

```json
{
  "build": ["cmake", "--build", "build", "--parallel", "4"],
  "test": ["ctest", "--test-dir", "build", "--output-on-failure", "--output-junit", "{junit}"],
  "timeout_seconds": 900,
  "show_output": true
}
```

From the project checkout:

```sh
harness intelligence verify . --verification-spec /path/to/verification.json
```

Or select a named workspace using `--workspace ALIAS` and optionally
`--repository REPO`. This is a separate **offline nono** run on the worker:
no gateway/knowledge credential, no permitted network destinations, no LAN
bridge, no managed-cache write grant. It uses the normal hardened profile
and fails before running commands unless the host IPC denial probe succeeds.
The primary checkout needs write access for the build and unique fresh JUnit
report; all dependencies must already be available offline. No install or
download is performed implicitly.

The operator selects trusted commands as argv arrays, never a shell string.
The build is optional; the test command must include a standalone
`{junit}` placeholder. The runner replaces it with a new path and requires
a nonempty report with actual test cases, no failures/errors/skips/disabled
cases, exit code zero, and unchanged approved tracked inputs and root
compilation databases. A failed gate returns exit code 1. Do not have the
agent edit files concurrently. Each command has a timeout and bounded output;
the report retains only output byte count/digest, JUnit outcome/digest,
duration, exact command and input fingerprints, not raw logs. Set
`show_output` to see live output on stderr. Do not put credentials in the
spec or use a command that deliberately logs secrets.

The worker writes reports to its private host state
`~/.local/state/modern-harness/worker/verification/` (or XDG_STATE_HOME).
These are operator-selected test executions, not a cryptographic attestation
or proof against a malicious test runner. A missing executable, timeout,
zero tests, malformed or stale JUnit, failed or skipped cases are not accepted.
The runner deliberately does not auto-approve lessons based on a report.
No real target-worker nono run has yet been performed. Controlled repeated
model editing runs, model-token accounting and visual benchmarks remain open.


## Declarative tool provisioning

For new configurations, use the optional desired version tables in
[managed Intelligence tools](managed-intelligence-tools.md) and
`harness deploy apply --install`. Manual setup remains available for
existing pinned installations and offline imports. A genuine compilation
database remains the project's responsibility.
