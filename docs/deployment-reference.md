# Deployment reference

[Docs](README.md) · [Quick deployment guide](deployment.md) · [Setup](setup.md)

This is the detailed topology, migration and security reference. For routine installation, updates and troubleshooting, start with the linked operational guides.

One host-independent TOML declares the system. Keep your real file outside every
agent-writable repository: `~/.config/modern-harness/harness.toml`.
Copy it to each participating host. Placement IDs are logical, not host-specific
code. Use `harness deploy use-host NAME` once per machine (or `HARNESS_HOST`);
no SSH, remote shell, Docker TCP socket or implicit installation.

## Inventory and ownership

| Logical service | Runtime | Dependencies / data |
| --- | --- | --- |
| inference | systemd / external | Existing Strata profile or OpenAI-compatible API |
| embedding | systemd / external | Hybrid embedding endpoint |
| qdrant | Compose / external | Persistent vector volume |
| knowledge | Compose / external | Qdrant, embedding; persistent lexical and memory data |
| routing | Compose / external | LiteLLM; inference and embedding |
| gateway | Compose / external | Intelligence Gateway; routing and knowledge |
| node, gpu | systemd / external | Local native exporters |
| prometheus | Compose / external | Derived scrape targets, persistent volume |
| grafana | Compose / external | Prometheus, persistent volume |
| webui | Compose / external | Gateway, persistent volume |
| phoenix | Compose / external | Optional independent HTTP UI |
| research | isolated Compose project / external | Explicit SearXNG, independent key and restricted egress |
| searxng | isolated research Compose project / external | JSON search, persistent cache; internal by default when colocated |
| agent | foreground | nono-protected OpenCode, gateway, knowledge |

The topology is strict: missing dependencies, invalid IDs, port collisions,
unknown settings and unsafe managed binds fail before launching. The same
Compose network uses the legacy container DNS names; separated services use
the configured host address. Only necessary managed ports are published, and
only on the resolved private IPv4 address (or explicit loopback for local HTTP UIs).
Agent traffic requires a privately reachable address even when colocated;
nono still isolates loopback. Managed Qdrant is never published when
colocated; when separated, TLS, a dedicated API key and a trusted certificate
are required. The optional CA file is mounted on the knowledge host.
`private_network = true` acknowledges an **operator-enforced** firewall/VPN;
it does not configure one. Restrict backend/embedding/metrics and admin ports
to their actual consumers. This single-tenant stack is not for public exposure.

## DNS-first host configuration

```toml
[hosts.compute]
address = "compute.example.internal"

[hosts.storage]
address = "storage.example.internal"
```

`address` is the advertised endpoint. By default it is also the listener
selector; optional host or per-service `bind` overrides accept a DNS name
or a literal private IPv4 address. Use explicit `bind = "127.0.0.1"` for
a local-only listener when the service has no LAN consumers.

- `deploy plan` and migration are offline: no name resolution.
- Apply/up/work/start resolve only the executing owner's actual listeners,
  once per distinct selector. DNS must resolve to exactly one RFC1918 IPv4
  address assigned to a local interface. Literal overrides must also be
  assigned locally. Public, wildcard, ambiguous and nonlocal binds fail
  before service changes. DNS resolving to loopback (for example an Ubuntu
  hostname mapped to 127.0.1.1) is rejected; correct DNS or use an explicit
  private bind override.
- Docker, embedding and exporter listeners receive literal IPs; native
  health probes use the pinned IP. Clients still use the advertised DNS name.
  Strata's saved profile must match the resolved listener or the existing
  explicit wildcard exception with a real private-network firewall.
- The applied manifest records resolved IPs. If DNS changes, re-run
  `deploy apply`; daily work and individual start/restart refuse stale
  bindings instead of silently reusing them. Explicit apply stops and replaces
  changed Harness-owned native units. Stop/down remain
  usable without DNS. Upgrading a pre-DNS manifest requires one explicit
  apply.

## Docker access on restricted hosts

By default Harness invokes the local Docker CLI as the current user. If the
host requires administrative Docker access (for example a NAS), opt in only
on that host:

```toml
[hosts.storage]
address = "storage.example.internal"
docker_sudo = true
```

Check `sudo docker container ls` and `sudo docker compose version` first.
Run Harness itself as your ordinary user, from a trusted checkout outside
the agent sandbox. All local Docker/Compose commands (including inventory,
apply, status, logs, service controls and down) then use sudo; native tools,
keys and Harness state stay under your user. Sudo authenticates through the
terminal; noninteractive invocation uses `sudo -n` and requires existing
authorization. If authentication has expired, retry from a terminal.

Only the selected Compose credential variable names are passed to
`sudo --preserve-env`; values are not in command arguments. The existing sudo
policy must allow these variables (no automatic sudoers changes). Elevated
Docker uses the target user's client configuration, not the invoking user's
`DOCKER_CONFIG`. No socket permissions, groups or DSM/system settings are
changed. Docker access is root-equivalent: do not grant it to the agent.
Switching this execution setting alone does not require service recreation.

## Persistent embedding cache

The embedding owner uses `~/.local/share/modern-harness/embedding` by default.
Both explicit model preparation and offline serving use the same path. Optionally
set `cache_dir = "~/models/embedding"` under `[embedding]` on an updated owner.
Keep it outside all agent-writable workspaces and caches. On first
`deploy apply --install`, a reusable owner-controlled legacy FastEmbed cache
(default `/tmp/fastembed_cache`) is copied into the persistent directory; the
original is retained. Only missing model files need downloading. The existing
service fingerprint causes a managed embedding restart; no database or
server/container migration is required. Leave the optional new field out of
an older server's TOML until its Harness package is upgraded.

## New setup

1. Install the package on each managed machine (`pip install '.[worker]'` on
   native compute, `pip install .` on Compose-only hosts; use a trusted venv).
   Install Docker Compose v2 where needed, Strata and its existing downloaded
   profile on the placed compute machine, exporters only if selected. Install
   the supplied nono profile on the agent machine. No automatic download of native tools or Strata weights.
   Embedding model preparation is explicit via `deploy apply --install`; runtime uses cached files.
2. Copy [distributed](../deployments/harness.example.toml) or
   [single-host](../deployments/harness.single.example.toml) example to the
   canonical path. Set actual DNS addresses (bind overrides are optional), saved model profile and
   actual model ID. Publish only what is required. Add optional services by
   placement, or leave existing Grafana etc. untouched / declare as external.
3. Save the same API key on gateway, routing, knowledge, and agent hosts
   (also WebUI host if managed); same independent gateway admin key on gateway
   and agent hosts if scoped intelligence is enabled. Set a separate project administrator key on the Knowledge owner and trusted project owner. Keep the backend key
   on routing and Prometheus hosts, and on native compute if doctor uses it.
   Use `harness key set api`, `gateway`, `inference` etc. See below.
4. On each host once:

   ```bash
   harness deploy use-host compute             # logical name for THIS host
   harness deploy plan                        # whole topology; pure/offline
   harness deploy apply --install             # only from trusted Harness checkout
   harness deploy status
   ```

   On native-only compute, `harness deploy apply` suffices if dense and sparse embedding models are already cached; otherwise use `--install` once. Apply compute and
   storage in dependency order; for more distributed layouts consult the plan
   and apply upstream hosts first. `--install` explicitly pulls/builds local
   Compose images; without it Compose never pulls/builds. On the agent placement,
   it also installs the optional declared [Intelligence tools](managed-intelligence-tools.md)
   (Funes and Serena/clangd) and prepares their local dependencies. A saved Strata
   profile is verified using `strata serve --profile ... --plan`. An existing
   wildcard listener requires `inference.allow_wildcard_listener = true` plus
   private-network acknowledgement and actual firewall restrictions.
5. For new projects, use the [project-scoped workflow](project-operations.md). The following is the older unscoped workflow for existing clients, from an approved checkout:

   ```bash
   harness work .
   # Optional OpenCode app:
   harness work . --lan
   ```

   If the host's Compose topology has been applied previously, work reuses it
   without rebuilding or recreating; it starts any stopped local managed
   services and checks the actual gateway model, knowledge and locally managed
   inference/embedding. It never deploys to other hosts. Global OpenCode
   settings remain `~/.config/modern-harness/opencode.json(c)`.

## Optional monitoring

Omit Grafana/Prometheus if not needed. To manage both on a chosen host:

```toml
[placement.prometheus]
host = "storage"

[placement.grafana]
host = "storage"
```

Set `harness key set grafana` on the Grafana owner. For an existing Grafana,
replace its placement with:

```toml
[placement.grafana]
host = "storage"
runtime = "external"
url = "https://grafana.example.internal"
```

Configure its Prometheus datasource yourself. External services are never
provisioned, started or stopped by Harness.

## Operations

```bash
harness deploy plan
harness status
harness doctor
harness logs knowledge
harness deploy apply           # reconcile local config, existing images only
harness deploy apply --install # explicit update/build and declared tools
harness down                   # local owned manifest only; never down -v
harness stop inference --allow-disruption
harness start inference
harness restart knowledge --allow-disruption
```

`deploy render --host storage --output /tmp/harness-render --source .`
generates inspectable Compose/config files without secrets or starting anything.
DNS selectors are resolved on the rendering machine; for offline inspection
use explicit numeric bind overrides. Only apply/start perform the required
local-interface ownership check.
The runtime stores its local generated files/manifest in private XDG state.
`status` shows local native/Compose state and the whole service graph;
`doctor` probes reachable HTTP endpoints and distinguishes unreachable,
internal and HTTP errors. Compose running state is not a full end-to-end
readiness proof. Check the real endpoints with `harness models`,
`harness knowledge stats`, and `harness agent . --check` from the agent.
Explicit `deploy apply` (or `harness up`) is reconciliation, not a blanket
shutdown. After preflight checks it reports the local service plan to stderr:
stopped services to start, running unchanged native units to keep, changed
owned native units to stop and restart, Compose reconciliation, and observed
unplaced/external services left untouched. All changed native units are
stopped before the new ones are started. Required installs/builds complete
before stopping services. Existing native units without a valid Harness
ownership marker are refused. Daily `harness work` never replaces an active
unit with a different fingerprint; use explicit apply. A changed saved Strata
profile revision also triggers replacement.

Compose uses its normal config/image reconciliation without orphan removal.
Identical generated configuration is reused rather than forcing recreation
through a new temporary path. The result reports the observed container state
and identity before/after (same container, recreated, started, not observed
running). Structured `service_plan` and `service_results` are returned on stdout;
human-readable plan/result is printed before/after deployment. External
services and other hosts are never controlled. If a changed native unit cannot
restart, the failure is reported; the previous process is not silently
resurrected and the applied manifest remains available for diagnosis.

Single-service commands operate on the current applied local manifest.
They never cascade to other services or install anything. Start/restart require
local managed dependencies to be running (healthy where reported by Compose);
remote/external dependencies are reported, not started or certified ready.
Stop/restart report configured transitive dependents, including remote clients,
and require `--allow-disruption` if any exist. `harness work` and `harness up`
start configured local services again. Exit the foreground OpenCode/LAN
session separately before down. Down stops the previously applied ownership
scope, even when the configuration has subsequently changed.

Stopping/removing placements requires an explicit down on their former owner
before applying the new topology. No cross-host data transfer, remote restart,
DNS changes or forced takeover of existing native units.

## Existing installations (migration)

* Before upgrading, preserve the current checkout/commit, the private
  worker.toml, server .env, Compose project name, existing volume names and
  backups of Qdrant/knowledge (and Grafana if managed). Do not remove
  old containers or volumes. The migration inventory below identifies old
  Harness-owned units; unrelated native processes must be stopped manually.
* Run on the agent host (replace placeholders with actual local values):

  ```bash
  harness deploy migrate-worker \
    --worker-address compute.example.internal \
    --server-address storage.example.internal \
    --project old_compose_project --allow-strata-wildcard
  ```

  Optional `--worker-bind` / `--server-bind` accept DNS or IPv4 overrides;
  neither is required. This reads the old worker config, preserves model/embedding/agent/workspace/
  intelligence settings, writes a new 0600 TOML without overwriting the old
  file, and requires existing Qdrant/knowledge volumes by default. Review
  custom aliases, any existing external URLs, optional monitoring and exact
  volume names; `--fresh` is only for a new empty deployment. If the old
  config has customized HTTPS gateway/knowledge URLs the migration stops and
  requires explicit configuration. A service/volume moved to another host
  needs a deliberate backup/restore. Docker must see the same volume names;
  use placement.volume for any nonstandard names. Existing Grafana and
  Prometheus are not automatically adopted by migration.
* Copy the reviewed central TOML to the other host(s). Select each local
  identity. Import only the required keys from the old .env on the server:

  ```bash
  harness key import-env /path/to/old/.env --only api gateway inference
  ```

  The importer does not execute dotenv content, print key values or overwrite
  saved keys. Select only missing key files whose variables exist in the old
  .env; use `harness key set NAME` for newly required keys. Existing worker
  key files are reused unchanged. The old
  `.env` and worker.toml are not used by the new runtime. Historical
  Compose/templates/start scripts remain recoverable from the pre-D commit.
* On **each host**, review the non-mutating migration inventory:

  ```bash
  harness deploy migration-plan
  # Optional: inspect this project's Compose labels on a native-only host too:
  # harness deploy migration-plan --scan-compose
  ```

  It reports exact project/service-labelled containers (including orphans),
  known Harness systemd units and local TCP listeners if `ss` is installed.
  A listener is not ownership evidence. Unknown processes are never killed.
  Existing persistent containers must match the configured named volume and
  mount destination; otherwise adoption fails before any service change.
  Native units with a valid Harness ownership marker can be adopted; explicit
  apply stops and replaces them if their configuration differs. Unknown
  processes require manual intervention. To intentionally retire a legacy
  service that will not be adopted, select it from the review:

  ```bash
  harness deploy retire-legacy --native inference --confirm
  harness deploy retire-legacy --container "$CONTAINER_ID" --confirm
  ```

  Use the full container ID from the inventory. These commands stop only the
  selected legacy targets, not already applied or declared external services.
  No container removal or data deletion. Retire a manually started Strata
  process using its original launcher, not Harness.

* Review existing volumes on the server (`docker volume ls`). On each owner
  host, apply in dependency order. A first apply with matching pre-existing
  managed services requires explicit adoption (changed, owned native services
  are then stopped and restarted automatically):

  ```bash
  harness deploy apply --install --adopt-existing
  harness deploy status
  ```

  New setups do not need `--adopt-existing`. Subsequent apply/work reuse the
  owned manifest without adoption. Roll back by stopping the new deployment
  and restoring the old checkout/config; backups and schema/data migration
  are the operator's responsibility.

## Credentials, not topology variables

Keys are loaded from existing 0600 files under the canonical configuration
directory, or explicitly provided environment variables. Only keys needed by
each Compose group are forwarded; the research project has no core keys.
No dotenv is sourced. The agent gets only its client credentials, never
backend, research, database or administrator keys. The hardened nono profile,
socket canary and privileged file probes remain mandatory.

| Key name | Environment alternative | Required by |
| --- | --- | --- |
| api | HARNESS_API_KEY | gateway/routing/knowledge/agent, optional WebUI |
| gateway | HARNESS_GATEWAY_ADMIN_KEY | scoped gateway and agent host only |
| project | HARNESS_PROJECT_ADMIN_KEY | Knowledge and trusted project owner |
| inference | INFERENCE_API_KEY | routing, authenticated inference metrics and owner diagnostics |
| vision | VISION_API_KEY | routing, optional independent vision endpoint |
| research | HARNESS_RESEARCH_KEY | research broker and host-side approved research |
| qdrant | QDRANT_API_KEY | separated TLS Qdrant and knowledge |
| grafana | GRAFANA_PASSWORD | only managed Grafana |
| review | HARNESS_REVIEW_KEY | optional independent review |

The only optional launch variables are `HARNESS_CONFIG` (nondefault path)
and `HARNESS_HOST` (overrides locally pinned ID). No host-specific exported
variables are necessary. Configuration defines the topology, not secrets.

## Limits

Deployment commands are local and do not install native prerequisites,
certificate infrastructure, DNS or firewalls. SearXNG can be managed or external. Strata's
saved model must be prepared; embedding preparation runs only with explicit --install. One placement per
logical service; replicas, failover and remote orchestration are not
implemented. Real Docker/nono/LAN/model acceptance must run on target hosts.

### Independent local vision endpoint (optional)

Coding stays on the configured Strata/inference route. The owner may run an
independent OpenAI-compatible multimodal server (e.g. a local GGUF VLM server
with its matching vision projector). Harness does **not** download models,
launch, stop, update or size that external service. Set its API key on the
managed routing owner using `harness key set vision`; configure the same
credential in the vision service through its own protected configuration.
Do not reuse the project or gateway administration key.

Add to the common owner-local topology:

```toml
[vision]
alias = "vision"
model_id = "local-vision" # exact actual API model ID

[placement.vision]
host = "compute"
runtime = "external"
url = "http://192.168.10.10:8090" # illustrative RFC1918 address; replace locally
```

This requires managed routing and Intelligence Gateway. The endpoint must
be a specific RFC1918 IPv4 root URL, not loopback, DNS, a public URL, or a
routing override. For HTTP the private-network acknowledgement must be set
and enforced by the operator; otherwise use verified HTTPS with an appropriate
certificate. Protect the endpoint with a firewall and authentication. The
vision credential is scoped to the routing container; the worker, reviewer,
and Knowledge service do not receive it. There is no fallover to a remote
provider. The separate alias is available for explicitly selected visual
recipes; it cannot replace the default coding alias. Reconcile the topology
on both owners, rebuilding the changed server-side Harness image explicitly.

`harness inference vision-check --alias vision --idle-confirmed` sends two
different fresh image challenges through the actual Gateway/LiteLLM route.
Both answers must match pixel-derived known facts. Success demonstrates
basic image grounding, not anatomical or design judgment, long-context
capacity, resource adequacy or simultaneous model operation.
