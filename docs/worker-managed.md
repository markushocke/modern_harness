# Managed Worker and sandboxed OpenCode

The NAS runs Compose. The Linux compute/agent worker owns direct Strata, FastEmbed
and optionally node/GPU exporters through transient **systemd user services**.
OpenCode and the local knowledge MCP run as descendants inside nono. No host service
is started from inside the sandbox. Model weights and the saved Strata profile remain
operator-owned. Existing llama-swap deployments remain supported separately, but
do not run them concurrently on the same compute resource.

## Setup

On the NAS, stop the old proxy/single backend only if replacing it. Configure
the existing single-engine gateway mode in the server's private `.env`:

```dotenv
GATEWAY_CONFIG=./config/litellm.single.yaml
INFERENCE_URL=http://worker.example.internal:8080/v1
INFERENCE_MODEL=<actual Strata model ID>
EMBED_URL=http://worker.example.internal:8081/v1
EMBED_MODEL=intfloat/multilingual-e5-large
EMBED_DIM=1024
```

Set `BIND_IP` to a trusted server interface (or use TLS/VPN). Configure the same
worker targets in `config/prometheus.yaml`. For direct Strata, check its actual
metrics endpoint and adapt `metrics_path` (the proxy scrape example assumes
`/metrics`). Keep separate strong secrets. Restrict worker ports to the NAS
with your host firewall. Upgrade the NAS and worker together.

```bash
docker compose up -d --build
```

On the worker, install the current supported nono release and matching OpenCode V2
pack, Strata, the already downloaded model profile, and any exporters you enable.
Set the Strata profile's actual bind interface and port 8080; verify direct
foreground serving and its model ID first, then stop the unmanaged instance.
Install Modern Harness into an isolated, **non-editable** trusted environment:

```bash
pipx install '.[worker]'
nono pull nolabs-ai/opencode
mkdir -p ~/.config/modern-harness ~/.config/nono/profiles
cp deployments/worker/worker.example.toml ~/.config/modern-harness/worker.toml
cp deployments/worker/nono-harness-opencode.json ~/.config/nono/profiles/harness-opencode.json
chmod 600 ~/.config/modern-harness/worker.toml
```

Edit the TOML to match the server address, actual saved Strata profile and model ID,
binding, context/output limits, optional exporter binaries and arguments. Only the
TOML is required for generating the OpenCode V2 provider and MCP configuration.
An optional trusted V2 JSONC file can supply additional agent settings; the Harness
provider/model and legacy Harness MCP entries are replaced. Keep the optional config
outside any agent-writable repository. FastEmbed may download weights on the first
explicit use; prewarm with `harness worker doctor` before agent sessions.

From a shell on the worker (with the key securely loaded into the environment):

```bash
harness worker up
harness worker status
harness worker doctor
cd /path/to/approved/git/project
harness agent --check
harness agent
# one-command alternative:
harness work .
# logs and explicit shutdown of managed services:
harness worker logs
harness worker down
```

`worker up` refuses to adopt existing unmanaged endpoints or different active
configurations; roll back newly started services when readiness fails. To change
settings, stop managed services first, edit TOML, then start again. Worker services
persist after agent exit; use the explicit down command. These are transient units
for a logged-in user, not automatic boot-time services. Use the same user for all
commands. Apply `--config /absolute/path.toml` before a worker subcommand or to
`agent/work`, or set `HARNESS_WORKER_CONFIG`.

## Security and acceptance

The launcher requires the supplied hardened nono profile and `--isolate net,loopback`.
The actual OpenCode command is exec'd inside nono after a live host Unix-socket
canary is denied. It also checks common privileged sockets without sending requests.
Linux Landlock filesystem restrictions and network namespaces alone do **not**
mediate pathname AF_UNIX connects; see
[nono's security docs](https://github.com/nolabs-ai/nono/blob/main/docs/cli/internals/landlock.mdx).
Never grant Docker, Podman, session bus/user-systemd, credential or SSH socket access.
Use an up-to-date patched nono with pathname mediation; fail closed if unavailable.
Use a dedicated user/container/VM for stronger isolation; nono shares the host kernel.

Only the selected checkout and index cache receive explicit extra write grants; the
pack contributes its own runtime permissions. Generated configuration is ephemeral,
outside the checkout. The API key is inherited, not in generated JSON or argv.
The proxy domain allowlist is derived from the configured server URLs; it is **not**
an authorization boundary by service/port. Verify effective grants and restrict NAS
services/firewall/TLS. The shared bearer key permits all knowledge clients to read/write
the single-tenant stack. Project scope and the note-approval instruction are not
per-user authorization. Never index secret-bearing files.

`harness agent --check` tests the real MCP initialize/list/call flow through stdio
inside nono, the Unix IPC canary and gateway/knowledge HTTP access. It does not
prove OpenCode's own provider transport or tool-calling; run OpenCode afterwards
and verify generation, tool calls, index/read and absence of unexpected network or
filesystem grants. Check that worker logs and device memory show only one inference
process, and confirm all services stop after `harness worker down`. Full real hardware
acceptance remains operator work.
