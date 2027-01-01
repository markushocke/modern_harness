# Managed Worker and sandboxed OpenCode

[Docs](README.md) · [Setup](setup.md) · [Project operations](project-operations.md)

**Current project entry point**, after owner-side deployment:

```bash
mkdir -p ~/work/demo
harness project create demo --root ~/work/demo
harness project qualify demo
harness project start demo --lan
```

Choose the terminal start without `--lan` for local work. Pair and attach using the project CLI. The legacy workspace commands below remain documented for existing clients.

The persistent services host runs Compose. The Linux compute/agent worker owns direct Strata, FastEmbed
and optionally node/GPU exporters through transient **systemd user services**.
OpenCode and the local knowledge MCP run as descendants inside nono. No host service
is started from inside the sandbox. Model weights and the saved Strata profile remain
operator-owned. Existing llama-swap deployments remain supported separately, but
do not run them concurrently on the same compute resource.

## Setup

Follow [deployment setup](deployment.md): install the trusted package,
configure the canonical topology, save keys and apply the local deployment.
On the agent host install the hardened profile once:

```bash
install -Dm600 deployments/worker/nono-harness-opencode.json ~/.config/nono/profiles/harness-opencode.json
harness work .
```

Global OpenCode V2 defaults live in `~/.config/modern-harness/opencode.json(c)`.
The selected checkout keeps project-specific instructions/overrides.
Use `harness agent . --check` for the actual sandboxed gateway and MCP check.

## Optional automatic knowledge lifecycle

Set `[intelligence.lifecycle] enabled = true` in the same harness.toml for automatic bounded task context, source sync and session-end learning. Enroll exact project verification and graph profiles once, and optionally preapprove public broker topics. See [Managed knowledge lifecycle](knowledge-lifecycle.md). Normal use is still `harness work .`.

## Multi-repository workspaces

Define an explicit group of sibling Git checkouts in the host-owned worker TOML:

```toml
[workspaces.example_platform]
root = "~/work/repos"
primary = "app"
write = ["app", "library"]
read = ["dependency"]
```

```bash
harness agent --workspace example_platform --check
harness work --workspace example_platform
harness agent --workspace example_platform --repository library
```

The root is a grouping directory only. Each named Git checkout receives its own
nono grant; read-only dependencies are not added to the write allowlist.
The primary or selected repository is OpenCode's working directory; its native
project instructions remain in effect. Review sibling instructions before changing
their code. No sibling repository is discovered or granted implicitly. Use
`harness agent .` for the previous single-checkout behavior. Linked Git worktrees
with metadata outside the checkout may require additional deliberate configuration
and real sandbox validation; no external Git metadata is granted automatically.

The knowledge MCP exposes approved aliases via `list_repositories`, explicit
`index_workspace`, and grouped `search_workspace`. The usual tools accept an
optional `repository` alias and default to the selected checkout. Read-only
filesystem grants still allow explicit indexing into remote knowledge storage.
These scopes are not remote authorization: the shared API key is single-tenant.

## Optional OpenCode app (LAN)

This is the W7 OpenCode-specific adapter, not an additional inference service.
It requires OpenCode v2 with native `POST /api/pair` and an up-to-date nono
supporting `--allow-unix-socket` and pathname Unix IPC mediation. Check your
worker's LAN address (`ip -br -4 addr`) and local CIDR (`ip -4 route`).

Add to the **host-owned** worker TOML, replacing these example addresses:

```toml
[agent.lan]
bind = "compute.example.internal" # or "192.168.10.5"
allow_from = "192.168.10.0/24"
port = 4096
allow_http = true
```

A hostname is resolved only when the LAN session starts. It must resolve to
exactly one RFC1918 IPv4 host address in the configured subnet; ambiguous,
wildcard, loopback, nonlocal and out-of-subnet addresses are rejected. The actual bind
and QR URL use that same pinned IP, so the phone does not require local DNS.

The example explicitly opts into **unencrypted HTTP** on a trusted private LAN.
Pairing codes, tokens, prompts and code can be observed on untrusted networks.
For HTTPS, configure `tls_cert` and `tls_key` as absolute paths (or paths
starting with `~/`) with a certificate trusted by your mobile device (the pinned IPv4 address
must be in the certificate IP SAN); omit
`allow_http` or leave it false. Do not forward the port from a router or expose
it through a public tunnel. Restrict the host firewall to the chosen client
subnet as well. The adapter binds a single RFC1918 IPv4 address, not every
interface, and checks the client's source subnet.

```bash
harness work --workspace example_platform --lan
# Or if worker services are already running:
harness agent --workspace example_platform --lan
# From another terminal: connect to the SAME server and choose the same session.
harness attach
# Fresh one-time QR code if needed:
harness pair
# Probe the published LAN URL, native app auth and replay denial:
harness lan-check
# With a privately trusted HTTPS CA:
# harness lan-check --ca-file ~/.config/modern-harness/lan-ca.pem
```

Stop the previous standalone agent before starting the LAN instance. The LAN
mode is a foreground server; `harness attach` starts the native OpenCode TUI
in another nono sandbox and points it at that exact server with `--server`.
Choose the same session in the app and the terminal session picker. The server
owns session state, tool permissions and MCPs. Closing the TUI does not stop
the server or the app; stopping the server disconnects the TUI. A lost session
causes the attachment to exit, never to fall back to a shared server. The
client uses only its own loopback and the current session's private Unix
frontend (`--block-net`, no gateway/knowledge credential, no extra cache grant).
Reloading worker TOML does not broaden the active session's approved checkouts.

The standalone TUI and the LAN server share the managed provider configuration.
Only sessions authorized for live research receive the longer, bounded
pre-header timeout described in [live research](live-research.md). Attached
terminals and mobile clients use the LAN server's provider; no separate
client model configuration is needed. Restart the owned session after
upgrading the worker.

Scan the automatically printed QR with the OpenCode app (or use the printed
connection link in a compatible browser). A new password is
generated each server start; the native one-time pairing code expires after
five minutes and the app must pair again after restart. Never post QR codes
or pairing URLs in shared logs/chats. A mode-0600 temporary session record
contains the password for `harness pair` and is removed on normal exit.

The foreground server and loopback relay run inside the same nono sandbox;
`--isolate net,loopback` and the privileged IPC canary are unchanged.
A host-owned, unique, mode-0600 Unix socket is the only additional socket
grant (connect-only). The sandbox's relay establishes bounded connections
to this socket; the host only relays already accepted LAN connections.
The inner relay always targets the fixed sandbox loopback OpenCode port.
No arbitrary target, host listener, privileged IPC, port grant, external
tunnel or cloud service is granted to the agent. The host checks both
authenticated readiness and unauthenticated rejection before opening the
LAN listener. Pairing is minted through a separate private host Unix socket
to the **same** OpenCode instance, not via a possibly unsandboxed shared
background service. The listener and relay are owned by the invocation.
Ctrl+C/SIGTERM/HUP unwind the listeners and owned processes, including active
streams. The owner-only session record is published atomically and cleaned up
on normal exit; stale records are not accepted after a killed process. Worker
inference/embedding services stay running.

### W7.5 acceptance (actual worker and device)

The automated `harness lan-check` uses the session's private Unix frontend to
mint a disposable pairing code, redeems it through the real LAN listener,
authenticates the session API using the resulting native token, and verifies
the same one-time code cannot be redeemed again. It also checks unpaired API
access is rejected. It never sends the admin password through the LAN or prints
the diagnostic code/token. TLS verification is not disabled (use
`--ca-file` if needed). The test intentionally creates and consumes a native
pairing token; it is not saved or reused.

Run the remaining hardware acceptance on the worker:

1. Verify installed OpenCode v2 and nono support the required features
   (`opencode --version`, `nono --version`, `nono run --help`).
2. Run `harness agent --workspace example_platform --check` for the
   actual gateway, MCP stdio handshake, scoped repository inventory and IPC
   probes; then start the LAN server. Its own IPC canary must also pass.
3. Run `harness lan-check` and require all four checks to pass. Scan a fresh
   QR with the app, send a prompt, invoke `harness_knowledge`, and verify
   the intended repository scope.
4. Run `harness attach` from a second terminal, select the same session,
   and verify changes/messages and permission requests are visible on
   both clients. Close the TUI; the mobile session must continue.
5. Check the client subnet/firewall, the actual nono grants and the absence of
   unexpected external communication. Stop the foreground server; the TUI
   must disconnect, `harness lan-check` must fail closed, and
   `ss -ltn 'sport = :4096'` (adjust for the configured port) must show no
   remaining LAN listener. Restart and verify old mobile credentials fail.

The automated regression suite exercises DNS validation, a fixed-target
stream relay including shutdown with active streams, token/replay protocol,
terminal attachment and signal cleanup. Where AF_UNIX is available, a
separate integration test launches a synthetic server subprocess, exercises
the real Unix + TCP listener and client attachment, and checks shutdown.
This does not replace the real nono/OpenCode/mobile acceptance above.

## Configuration reference

See [canonical topology and credentials](deployment.md) and the
[example TOML](../deployments/harness.example.toml).

## Security and acceptance

The launcher requires the supplied hardened nono profile and `--isolate net,loopback`.
The actual OpenCode command is exec'd inside nono after a live host Unix-socket
canary is denied. It also checks common privileged sockets without sending requests.
Expected IPC probe denials are excluded from nono's interactive save-profile
suggestions using session-local `--suppress-save-prompt` paths, including the
unique canary. They remain denied and visible in diagnostics. Never save a
modified hardened profile from an interactive denial review; cancel that review
and use the supplied profile. If necessary, restore the original profile once.
Linux Landlock filesystem restrictions and network namespaces alone do **not**
mediate pathname AF_UNIX connects; see
[nono's security docs](https://github.com/nolabs-ai/nono/blob/main/docs/cli/internals/landlock.mdx).
Never grant Docker, Podman, session bus/user-systemd, credential or SSH socket access.
The optional LAN adapter grants only its own fresh dedicated relay socket.
Use an up-to-date patched nono with pathname mediation; fail closed if unavailable.
Use a dedicated user/container/VM for stronger isolation; nono shares the host kernel.

Only explicitly writable checkouts and the index cache receive extra write grants; the
pack contributes its own runtime permissions. Generated configuration lives in an
ephemeral read-only directory outside the checkout; no worker-state parent directory
is granted. The API key is inherited, not in generated JSON or argv.
The proxy domain allowlist is derived from the configured server URLs; it is **not**
an authorization boundary by service/port. Verify effective grants and restrict server
services/firewall/TLS. The shared bearer key permits all knowledge clients to read/write
the single-tenant stack. Project scope and the note-approval instruction are not
per-user authorization. Never index secret-bearing files.

`harness agent --check` tests the real MCP initialize/list/call flow through stdio
inside nono, the Unix IPC canary and gateway/knowledge HTTP access. It does not
prove OpenCode's own provider transport or tool-calling; run OpenCode afterwards
and verify generation, tool calls, index/read and absence of unexpected network or
filesystem grants. Check that worker logs and device memory show only one inference
process, and confirm all services stop after `harness down`. Full real hardware
acceptance remains operator work.
