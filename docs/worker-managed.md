# Managed Worker and sandboxed OpenCode

The NAS runs Compose. The Linux compute/agent worker owns direct Strata, FastEmbed
and optionally node/GPU exporters through transient **systemd user services**.
OpenCode and the local knowledge MCP run as descendants inside nono. No host service
is started from inside the sandbox. Model weights and the saved Strata profile remain
operator-owned. Existing llama-swap deployments remain supported separately, but
do not run them concurrently on the same compute resource.

## Setup

On the NAS, use the direct single-engine gateway mode. For a fresh install,
generate a private server `.env` once from the repository root:

```bash
sh deployments/server/init-env.sh worker.example.internal <actual-model-id> <NAS-LAN-IPv4>
docker compose up -d --build
```

Replace the placeholders before running. The helper generates separate random
gateway, Grafana and inference keys and refuses to overwrite an existing `.env`.
If the inference backend already requires a key, set `INFERENCE_API_KEY` securely
before initialization or edit the resulting file to match. It does not configure
Strata authentication or start/install anything itself.

For existing deployments, set these values in the existing `.env` (preserve
secrets, volumes and other deployment settings):

```dotenv
HARNESS_WORKER_HOST=worker.example.internal
GATEWAY_CONFIG=./config/litellm.single.yaml
INFERENCE_MODEL=<actual Strata model ID>
HARNESS_INFERENCE_METRICS_PATH=/metrics/prometheus
EMBED_MODEL=intfloat/multilingual-e5-large
EMBED_DIM=1024
```

Remove old explicit `INFERENCE_URL` and `EMBED_URL` entries if you want them
derived from `HARNESS_WORKER_HOST`. Prometheus renders the worker scrape addresses
from that same host at container start. For custom server-side monitoring set
`HARNESS_SERVER_HOST` on the NAS and use `__HARNESS_SERVER_HOST__` in the template. Verify the actual Strata metrics endpoint
and adjust the path if needed; custom Prometheus configurations can retain
explicit targets. Set `BIND_IP` to a trusted server interface (or use TLS/VPN).
Restrict worker ports to the NAS with your firewall. Upgrade NAS and worker together.

On the Linux worker, install the current supported nono release and matching
OpenCode V2 pack, Strata, the already downloaded model profile, and any exporters
you enable. Set the Strata profile's actual bind interface and port 8080; verify
direct foreground serving and its model ID first, then stop the unmanaged instance.
Install Modern Harness into an isolated, **non-editable** trusted environment:

```bash
pipx install '.[worker]'
nono pull nolabs-ai/opencode
mkdir -p ~/.config/modern-harness ~/.config/nono/profiles
cp deployments/worker/worker.example.toml ~/.config/modern-harness/worker.toml
cp deployments/worker/nono-harness-opencode.json ~/.config/nono/profiles/harness-opencode.json
chmod 600 ~/.config/modern-harness/worker.toml
```

Edit the TOML to set `server.host` to the NAS hostname (e.g. `nas.example.internal`),
the actual saved Strata profile and model ID,
binding, context/output limits, optional exporter binaries and arguments. Only the
TOML is required for generating the OpenCode V2 provider and MCP configuration.
A host-owned V2 `~/.config/modern-harness/opencode.json` or `opencode.jsonc`
is discovered automatically. Specify `agent.config` to select an alternative absolute
path (or resolve ambiguity if both files exist). These supply host-wide defaults; the Harness provider/model and legacy Harness MCP entries in that file
are replaced. Keep that optional file outside all approved repositories.
Project-specific `opencode.json` (or `opencode.jsonc`) and `AGENTS.md` stay in the
selected checkout and are discovered by OpenCode from its working directory. Do
not set `agent.config` to a project file or copy project instructions into a global
directory. The launcher generates only session defaults in a temporary config
directory (`OPENCODE_CONFIG_DIR`); native project settings can override those defaults.
For Harness inference and knowledge, use the same `harness/<server.model>` and
avoid redefining the generated `harness` provider or `harness_knowledge` MCP server
in the project. OpenCode V2 configuration must use the V2 schema.
FastEmbed may download weights on the first
explicit use; prewarm with `harness worker doctor` before agent sessions.

From a shell on the worker, save the NAS's `HARNESS_API_KEY` once (hidden prompt):

```bash
harness worker set-key
# Only if Strata requires a backend key for health/model checks:
harness worker set-key --inference
```

The keys are stored in owner-only files at `~/.config/modern-harness/api.key` and
`inference.key`, respectively; environment variables of the same name take precedence.
The inference key only serves the doctor's model check, not OpenCode. Configure
Strata's own backend authentication separately. The API key is inherited into nono
without requiring access to the key file. No manual exports are needed for routine use.

Then start from the worker:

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

## Configuration reference

| Variable | Role | Required / default |
| --- | --- | --- |
| `HARNESS_WORKER_HOST` | NAS: worker DNS name / IPv4 | `host.docker.internal` for local Compose; set for distributed |
| `BIND_IP` | NAS: server listen IP | `127.0.0.1`; configure trusted LAN IP for remote worker |
| `HARNESS_API_KEY` | NAS + worker: same gateway/knowledge key | Required; init generates, worker set-key saves |
| `GRAFANA_PASSWORD` | NAS: Grafana admin password | Required; init generates |
| `INFERENCE_API_KEY` | NAS and optional worker doctor | Required on NAS; match backend if authenticated |
| `INFERENCE_MODEL` | NAS: actual Strata model ID | Required; match worker `inference.model_id` |
| `GATEWAY_CONFIG` | NAS: gateway mode | Direct: `./config/litellm.single.yaml` (init sets it) |
| `HARNESS_INFERENCE_METRICS_PATH` | NAS: metrics endpoint | `/metrics` default; direct init sets `/metrics/prometheus` |
| `EMBED_MODEL`, `EMBED_DIM` | NAS: embeddings | Example/initializer supplies multilingual-e5-large and 1024 |
| `HARNESS_SERVER_HOST` | NAS: custom monitoring targets; worker: NAS DNS name / IPv4 | Default `host.docker.internal` in Compose; optional environment override of worker `server.host` |
| `HARNESS_WORKER_CONFIG` | Worker: alternative TOML file | Optional, defaults to `~/.config/modern-harness/worker.toml` |
| `INFERENCE_URL`, `EMBED_URL` | NAS: explicit endpoint overrides | Optional; otherwise derived from worker host |
| `HARNESS_GATEWAY_URL`, `HARNESS_URL` | Standalone CLI endpoints | Optional; otherwise derived from worker TOML or server host |

Explicit `server.gateway` and `server.knowledge` in the TOML override derived URLs
(for custom ports, TLS or reverse proxies). Managed OpenCode uses the same resolved
TOML URLs for its provider, MCP and nono domain allowlist. The native CLI reads the
same TOML and key by default; explicitly set CLI endpoint variables take precedence
for standalone calls. Host names and normal operational settings are not secrets.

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
Use an up-to-date patched nono with pathname mediation; fail closed if unavailable.
Use a dedicated user/container/VM for stronger isolation; nono shares the host kernel.

Only explicitly writable checkouts and the index cache receive extra write grants; the
pack contributes its own runtime permissions. Generated configuration lives in an
ephemeral read-only directory outside the checkout; no worker-state parent directory
is granted. The API key is inherited, not in generated JSON or argv.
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
