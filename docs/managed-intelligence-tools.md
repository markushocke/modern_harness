# Declarative local Intelligence tools

[Docs](README.md) · [Setup](setup.md) · [Project isolation](project-isolation.md)

| Native tool | Purpose | Scope |
| --- | --- | --- |
| Funes | Local session recall | Project generation |
| Serena / language server | Code navigation | Approved checkout |
| Harness adapters | Knowledge and verification | Active permissions |

On the owning host, review the configuration, then explicitly prepare it with `harness deploy apply --install`. No dependency installation is initiated inside an agent sandbox.

Tools are optional native dependencies of the **agent placement**, not new
services. Configure once in the canonical host-independent `harness.toml`:

```toml
[intelligence.session_memory]
enabled = true
version = "1.14.0"

[intelligence.semantic_navigation]
enabled = true
version = "2.1.0"
clangd = "clangd-18"
python = "/usr/bin/python3"
prepare_project = true # optional: create only the minimal missing .serena/project.yml
```

On the host owning `placement.agent`:

```sh
harness deploy plan
harness deploy apply --install
harness deploy status
harness agent . --check
harness work .
```

Only `deploy apply --install` downloads or installs declared tools. The
ordinary apply/agent/work commands never download them and report which
installation is missing, outdated or invalid. The same canonical TOML may
be used on storage or inference hosts; neither provisions agent tools there.
`--install` retains its existing Compose/embedding installation meaning.
No SSH, sudo, system package installation, unpinned latest, shell installer,
or increase in the agent's network allowlist is performed.

## What is actually installed

- **Funes:** selects the Linux x86_64/aarch64 binary from the pinned upstream
  Hugging Face release bucket, checks the tagged VERSION and SHA256SUMS,
  verifies downloaded bytes and executable version, then prewarms the
  dedicated model cache with synthetic text. Recall runs with the offline
  setting afterwards. No private history or key is used in installation.
  The publisher's HTTPS manifest is the trust root, not an independent
  signature. For a stronger operator pin add `sha256 = "..." ` with the
  actual independently verified platform-specific release binary digest.
- **Serena:** obtains the pinned uv Linux native executable from its official
  PyPI wheel and verifies the wheel SHA-256 and executable version, then
  uses it to create a dedicated venv for the pinned Serena version,
  hash-lock dependencies and install with required hashes. The bootstrap
  uv version defaults to 0.9.18 and can be set using `uv_version` in the
  same table. A compatible existing Python (3.11–3.14 for the selected
  Serena version) is required; Harness does not modify system Python.
  No upstream plugins or global OpenCode configs are installed.
- **clangd:** the default uses the host's existing LLVM 18 clangd and pins
  its binary digest. Alternatively, ask Harness to install an official
  Linux x86_64 clangd release archive, without root:

```toml
[intelligence.semantic_navigation.clangd_release]
version = "18.1.3"
archive_sha256 = "<independently verified SHA-256 of clangd-linux-18.1.3.zip>"
```

  Replace the placeholder with a real hash. The archive is checked first,
  unpacked with bounded size and safe paths, and its executable version and
  complete compiler resource tree are pinned. The old upstream release
  need not publish a trusted checksum automatically; no unverified archive
  is executed. On other architectures specify an existing clangd binary.
  The configuration's `clangd` field is used only without `clangd_release`.
  Serena still requires a genuine C++ compilation database from your build.
  With `prepare_project = true` a managed launch (including `--check`) creates
  the minimal missing C++ read-only Serena project file in the approved
  writable checkout; it does not overwrite existing project settings or
  run CMake. The flag defaults to false.

## Desired state and safety

The topology stores only desired versions/options, not machine-derived
installation paths. A private host receipt at
`$XDG_STATE_HOME/modern-harness/deploy/<project>/<host>/tools.json`
(default `~/.local/state/...`) records resolved local runtime contracts
and digests. Native generations live under
`$XDG_DATA_HOME/modern-harness/tools/deploy/<project>/<host>/`
(default `~/.local/share/...`). Both locations are separate from private
per-workspace Funes transcripts and the writable agent cache.

Repeated installation of unchanged, verified tools is a no-op for those
tools. An upgrade creates a new generation and atomically activates the
complete set only when all required tools pass checks. Failed installs
preserve the previous receipt/generation. The old deployment specification
must be restored to use an old release after a failed version upgrade.
Runtime revalidates the executable, cache and dependency fingerprints,
without downloading; actual nono grants are derived from the resolved
runtime spec. Old generations and session histories are never automatically
deleted. Disable a tool with `enabled = false` (or remove its table).
`--no-session-memory` disables the memory tool on one managed launch even
if the declared install is missing. Other tools remain active.

Funes and Serena also retain their explicit manual/local-artifact installation
commands for offline import or overriding an individual host configuration.
See [session memory](session-memory.md) and [code intelligence](intelligence-next.md).

## Verification

The deployment tests check owner-only provisioning, pure plan/projection,
no hidden installation, checksum/redirect failures, safe archive extraction,
same-version reuse, rollback of multi-tool activation, tampering detection,
and create-only project preparation. Production release downloads,
real nono/Serena/clangd/Funes integration, target model prewarming and
hardware quality acceptance must still be verified on the actual worker.
