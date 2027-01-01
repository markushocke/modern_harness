# Deploy & operate

[Home](../README.md) · [Setup](setup.md) · [CLI](cli.md) · [Detailed reference](deployment-reference.md)

One private TOML, one logical identity per machine. Each host reconciles only its own services — no remote execution, no blanket shutdown.

## Choose the topology

```mermaid
flowchart LR
    subgraph C["compute"]
        A["Agent / nono"]
        I["Inference"]
        E["Embeddings"]
    end
    subgraph S["storage"]
        G["Gateway · LiteLLM"]
        K["Knowledge · Qdrant"]
        P["Optional metrics / research"]
    end
    A --> G
    A --> K
    G --> I
    K --> E
    G --> K
    P -.-> G
```

| Layout | Start from | Host IDs |
| --- | --- | --- |
| Single machine | [Example TOML](../deployments/harness.single.example.toml) | `local` |
| Separated compute and storage | [Example TOML](../deployments/harness.example.toml) | `compute`, `storage` |
| Existing external services | Same TOML, explicit external placements | owner-defined |

## New setup

Follow the [installation walkthrough](setup.md) for venv, keys and sandbox prerequisites. Then on each owner:

```bash
harness deploy use-host compute  # select THIS machine's logical ID
harness deploy plan
harness deploy apply --install
harness deploy doctor
```

Apply upstream services first: compute, then storage. On one host use `local`. Install mode explicitly prepares missing dependencies and builds/pulls images. Routine apply doesn't install or build; it reconciles existing artifacts.

## DNS-first host configuration

Keep `~/.config/modern-harness/harness.toml` outside the repo, with mode 600 and parent mode 700. Use the same reviewed topology on all owners.

```toml
[hosts.compute]
address = "compute.example.internal"
bind = "192.168.10.10" # illustrative private IPv4

[hosts.storage]
address = "storage.example.internal"
bind = "192.168.10.20" # illustrative private IPv4
```

| Setting | Meaning |
| --- | --- |
| `address` | Advertised service hostname or private address; must work from all consumers |
| `bind` | Listener selector; optional, defaults to the host address |
| `docker_sudo` | Only if this local Docker host requires administrative access |
| `private_network` | Acknowledgement of operator-enforced private networking, not a firewall |

Managed listeners resolve to an owned RFC1918 IPv4 (or permitted local loopback for local-only services). Same-network Compose services use container names. Backend and agent routes remain private. DNS changes require explicit apply. Use `deploy use-host` if automatic identity detection is ambiguous. For checks and resolution rules see [network troubleshooting](qualification.md#1-network-and-service-health).

## Credentials, not topology variables

Use `harness key set NAME` on owners needing the secret. Enter secrets privately, with the same value for each shared purpose and different values for independent purposes.

| Name | Consumers |
| --- | --- |
| `api` | Routing, Gateway, Knowledge, agent; optional WebUI |
| `gateway` | Gateway and trusted agent owner |
| `project` | Knowledge and trusted project owner |
| `inference` | Routing, optional authenticated metrics and diagnostics |
| `vision` | Routing only, if independent vision route is configured |
| `research` | Optional isolated public research |
| `qdrant` | Separated TLS Qdrant and Knowledge |
| `grafana` | Managed Grafana |
| `review` | Optional independent review |

The backend credentials must match the corresponding externally configured service. Admin credentials never go into the sandbox. See [credential storage and environment alternatives](deployment-reference.md#credentials-not-topology-variables).

## Operations

| Task | CLI on its owner |
| --- | --- |
| Inspect dependency graph | `harness deploy plan` |
| Reconcile existing configuration | `harness deploy apply` |
| Install / rebuild updated images | `harness deploy apply --install` |
| Check containers and native units | `harness deploy status` |
| Check real HTTP endpoints and managed scrape jobs | `harness deploy doctor` |
| Read service logs | `harness deploy logs knowledge` |
| Restart only the selected inference service | `harness deploy restart inference --allow-disruption` |
| Stop the local owned stack, preserving volumes | `harness deploy down` |

> Stop affected project owners before restarting a shared service. Apply keeps unchanged services running when possible; it is not a guaranteed restart. Restart is explicit, and the disruption flag acknowledges dependents. External services are never controlled.

### Update an existing topology

On each owner, from its trusted checkout and activated Harness venv:

```bash
git status --short          # resolve local modifications first
git pull --ff-only
# compute / agent: pip install '.[worker]'
# storage only:    pip install .
```

Compute: `harness deploy apply` (use `--install` if a new declared dependency is required). Storage: `harness deploy apply --install` when the Harness image changes. Then `harness deploy doctor` on both.

Updates preserve named volumes and registered project generations; they do not automatically reset project knowledge. Back up before schema upgrades or moving storage.

## Optional monitoring

```toml
[placement.prometheus]
host = "storage"

[placement.grafana]
host = "storage"
```

Set `harness key set grafana` on the managed owner. For an existing Grafana:

```toml
[placement.grafana]
host = "storage"
runtime = "external"
url = "https://grafana.example.internal"
```

Use the **actual** external address and port; configure its Prometheus datasource yourself. [Telemetry and scrape checks →](observability.md)

## Independent local vision endpoint (optional)

If the existing coding route accepts images, use that alias directly. A second model or service is not required. Otherwise the owner can configure a distinct private OpenAI-compatible endpoint. [Vision setup →](vision.md)

## Docker access on restricted hosts

Use ordinary user privileges for Harness. On the host that requires sudo for Docker only, merge `docker_sudo = true` into its `[hosts.<id>]` table. Check access with `sudo docker compose version`. Never grant privileged Docker sockets to the agent. [Restricted host details →](deployment-reference.md#docker-access-on-restricted-hosts)

## Existing installations (migration)

1. Preserve the current commit/configuration and make protected database and volume backups.
2. Run `harness deploy migration-plan`; inspect exact owner-labelled resources.
3. Review the [legacy TOML and key migration steps](deployment-reference.md#existing-installations-migration).
4. Explicitly adopt matching existing resources with `harness deploy apply --install --adopt-existing` only after review, then verify both owners.

Do not remove or recreate volumes blindly. Moving a database between hosts requires deliberate backup/restore. For project-generation data instead see [reset and legacy migration](project-operations.md#reset-and-delete).

## Further reference

[Complete service inventory, networking, data cache, privileges, migration and limits](deployment-reference.md) · [Track real qualification](qualification.md)
