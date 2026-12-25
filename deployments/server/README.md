# Server setup

The server hosts stable APIs, persistent knowledge and operational monitoring. It does not need to execute language models.

![Server and worker architecture](../../docs/architecture.svg)

| Server | Worker |
| --- | --- |
| Intelligence Gateway, private LiteLLM, FastAPI / MCP | llama-swap, inference backends, embedding worker |
| Qdrant, SQLite | Model weights and compute resources |
| Prometheus, Grafana | Metrics exporters |
| Optional Open WebUI, Phoenix | Optional indexing CLI |

The server can run on any compatible Docker host. See [worker setup](../worker/README.md) and [architecture](../../ARCHITECTURE.md).

## 1. Configure

Requirements: Docker Engine with Compose, network access to the worker, persistent local storage, and sufficient resources for the chosen services.

From the repository root:

```bash
cp .env.example .env
chmod 600 .env
openssl rand -hex 32
```

Generate distinct secrets for the gateway and Grafana. Edit `.env`:

```dotenv
BIND_IP=127.0.0.1
HARNESS_API_KEY=<generated-secret>
GRAFANA_PASSWORD=<another-generated-secret>
HARNESS_WORKER_HOST=worker.example.internal
INFERENCE_MODEL=coding-dense
INFERENCE_FAST_MODEL=coding-fast
INFERENCE_API_KEY=<same-key-as-worker>
EMBED_MODEL=intfloat/multilingual-e5-large
EMBED_DIM=1024
```

For a distributed deployment set `HARNESS_WORKER_HOST` to the reachable worker DNS name or IPv4. Compose derives the inference and embedding URLs; optional explicit `INFERENCE_URL` and `EMBED_URL` entries override these defaults. Remove stale explicit entries when migrating. Set `BIND_IP` to a trusted server interface if remote clients need access, or keep loopback binding and use a TLS reverse proxy or VPN. For standalone mode retain `HARNESS_WORKER_HOST=host.docker.internal` and ensure worker listeners are reachable from containers.

For remote MCP clients, set `MCP_ALLOWED_HOSTS` in `.env` to the actual host and port used in the client URL (for example `MCP_ALLOWED_HOSTS=nas.example.internal:8001,192.168.1.10:8001`). The loopback hosts remain allowed. If a browser client sends an Origin header, explicitly allow its trusted origin via `MCP_ALLOWED_ORIGINS`. Keep DNS-rebinding protection and bearer authentication enabled. Recreate the knowledge container after changing these values.

For direct single-backend mode, set `GATEWAY_CONFIG=./config/litellm.single.yaml` and the real backend model ID. Otherwise the worker must provide both llama-swap aliases.

Prometheus renders its default worker targets from `HARNESS_WORKER_HOST` on startup. For optional custom server-side monitoring (e.g. NAS node exporter or SNMP), set `HARNESS_SERVER_HOST` and use `__HARNESS_SERVER_HOST__` in the YAML template, e.g. `"__HARNESS_SERVER_HOST__:9100"` or `"__HARNESS_SERVER_HOST__:9116"`. Both host variables default to `host.docker.internal` for local Compose. Set `HARNESS_INFERENCE_METRICS_PATH` if needed (default `/metrics`, direct Strata may use `/metrics/prometheus`). Existing customized targets can remain explicit; edit them if necessary. Disable jobs for exporters not installed. Scrape the proxy's own metrics; never use a model-waking upstream route. Compose supplies the configured inference API key as a Prometheus bearer credential file. Recreate Prometheus when changing the key. Backend-specific metrics may require a different dashboard.

For a **fresh direct Strata deployment**, the following helper generates a private
`.env` with defaults, four distinct keys and single-engine mode:

```bash
sh deployments/server/init-env.sh worker.example.internal <actual-model-id> <server-LAN-IPv4>
```

Replace placeholders before running. An optional fourth argument sets `HARNESS_SERVER_HOST` for custom monitoring. This never overwrites an existing `.env`;
if backend authentication is enabled, match the backend key.

For the upgraded endpoint, the intelligence_gateway service publishes the
existing port 4000; LiteLLM is internal. Ordinary requests remain
unaugmented. To enable automatic checkout-scoped context, configure the
independent HARNESS_GATEWAY_ADMIN_KEY and enable it on the worker as described
in [Intelligence Gateway](../../docs/intelligence-gateway.md). Keep a private
network and update knowledge and gateway together. Existing Grafana users
can start just gateway, knowledge and intelligence_gateway and import the new
dashboard without deploying another Grafana.

## 2. Start

```bash
docker compose config --quiet
docker compose up -d --build
docker compose ps
docker compose logs --tail 50
```

Optional: `docker compose --profile ui --profile tracing up -d`. These interfaces bind to loopback by default; Phoenix does not yet receive end-to-end traces automatically.

## 3. Verify

```bash
curl -fsS http://127.0.0.1:8001/health
curl -fsS http://127.0.0.1:4000/v1/models \
  -H "Authorization: Bearer $HARNESS_API_KEY"
```

Export the configured API key in the shell before the second command; use the configured server address if not bound to loopback. A health response does not prove that inference or embeddings are reachable. Verify a generation request and a knowledge query after indexing.

Open the [Knowledge Explorer](../../docs/knowledge-explorer.md) at `http://<server>:8001/explorer`. Use the same server bearer key for actual data retrieval.

## 4. Operations

Keep Qdrant on the private Compose network. Use local persistent volumes; do not put live database files on network shares. Back up the stopped knowledge and Qdrant volumes together, plus configuration and other state as required. Restrict client and worker access with network controls. Do not expose this single-tenant stack directly to the public internet.

[Full step-by-step setup](../../docs/setup.md) · [Worker setup →](../worker/README.md)
