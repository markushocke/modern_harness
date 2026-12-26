# Deployment topology (D1–D6)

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
| searxng | external | Operator-managed search service |
| agent | foreground | nono-protected OpenCode, gateway, knowledge |

The topology is strict: missing dependencies, invalid IDs, port collisions,
unknown settings and unsafe managed binds fail before launching. The same
Compose network uses the legacy container DNS names; separated services use
the configured host address. Only necessary managed ports are published, and
only on the specified private IPv4 address (or loopback for local HTTP UIs).
Agent traffic requires a privately reachable address even when colocated;
nono still isolates loopback. Managed Qdrant is never published when
colocated; when separated, TLS, a dedicated API key and a trusted certificate
are required. The optional CA file is mounted on the knowledge host.
`private_network = true` acknowledges an **operator-enforced** firewall/VPN;
it does not configure one. Restrict backend/embedding/metrics and admin ports
to their actual consumers. This single-tenant stack is not for public exposure.

## New setup

1. Install the package on each managed machine (`pip install '.[worker]'` on
   native compute, `pip install .` on Compose-only hosts; use a trusted venv).
   Install Docker Compose v2 where needed, Strata and its existing downloaded
   profile on the placed compute machine, exporters only if selected. Install
   the supplied nono profile on the agent machine. No automatic download of native tools or Strata weights.
   Embedding model preparation is explicit via `deploy apply --install`; runtime uses cached files.
2. Copy [distributed](../deployments/harness.example.toml) or
   [single-host](../deployments/harness.single.example.toml) example to the
   canonical path. Set actual addresses, binds, saved model profile and
   actual model ID. Publish only what is required. Add optional services by
   placement, or leave existing Grafana etc. untouched / declare as external.
3. Save the same API key on gateway, routing, knowledge, and agent hosts
   (also WebUI host if managed); same independent gateway admin key on gateway
   and agent hosts if scoped intelligence is enabled. Keep the backend key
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
5. On the agent machine, from an approved checkout:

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

## Operations

```bash
harness deploy plan
harness status
harness doctor
harness logs knowledge
harness deploy apply           # reconcile local config, existing images only
harness deploy apply --install # explicit update/build and declared tools
harness down                   # local owned manifest only; never down -v
```

`deploy render --host storage --output /tmp/harness-render --source .`
generates inspectable Compose/config files without secrets or starting anything.
The runtime stores its local generated files/manifest in private XDG state.
`status` shows local native/Compose state and the whole service graph;
`doctor` probes reachable HTTP endpoints and distinguishes unreachable,
internal and HTTP errors. Compose running state is not a full end-to-end
readiness proof. Check the real endpoints with `harness models`,
`harness knowledge stats`, and `harness agent . --check` from the agent.
Stopping/removing placements requires an explicit down on their former owner
before applying the new topology. No cross-host data transfer, remote restart,
DNS changes or forced takeover of existing native units.

## Existing installations (migration)

* Before upgrading, preserve the current checkout/commit, the private
  worker.toml, server .env, Compose project name, existing volume names and
  backups of Qdrant/knowledge (and Grafana if managed). On the legacy host
  stop known conflicting native units using the old CLI before replacing it;
  do not delete data. Do not remove old containers with `-v`.
* Run on the agent host (replace placeholders with actual local values):

  ```bash
  harness deploy migrate-worker \
    --worker-address compute.example.internal --worker-bind 192.168.10.10 \
    --server-address storage.example.internal --server-bind 192.168.10.20 \
    --project old_compose_project --allow-strata-wildcard
  ```

  This reads the old worker config, preserves model/embedding/agent/workspace/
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
  saved keys. Existing worker key files are reused unchanged. The old
  `.env` and worker.toml are not used by the new runtime. Historical
  Compose/templates/start scripts remain recoverable from the pre-D commit.
* Before applying, inspect `docker compose ls` and `docker volume ls`
  for the old project on the server. Confirm the plan/render, and use
  `deploy apply --install` on Compose hosts. Compatible service names and
  volume names permit Compose reconciliation; no automatic orphan removal.
  Stop legacy services that are intentionally no longer managed manually.
  Roll back by stopping the new deployment and reverting to the old checkout
  and configuration; data migrations/backups are the operator's responsibility.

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
| inference | INFERENCE_API_KEY | routing, authenticated inference metrics |
| research | HARNESS_RESEARCH_KEY | research broker and host-side approved research |
| qdrant | QDRANT_API_KEY | separated TLS Qdrant and knowledge |
| grafana | GRAFANA_PASSWORD | only managed Grafana |
| review | HARNESS_REVIEW_KEY | optional independent review |

The only optional launch variables are `HARNESS_CONFIG` (nondefault path)
and `HARNESS_HOST` (overrides locally pinned ID). No host-specific exported
variables are necessary. Configuration defines the topology, not secrets.

## Limits

Deployment commands are local and do not install native prerequisites,
certificate infrastructure, DNS or firewalls. SearXNG is external. Strata's
saved model must be prepared; embedding preparation runs only with explicit --install. One placement per
logical service; replicas, failover and remote orchestration are not
implemented. Real Docker/nono/LAN/model acceptance must run on target hosts.
