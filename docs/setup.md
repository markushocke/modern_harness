# Get started

[Home](../README.md) · [Deployment](deployment.md) · [CLI](cli.md) · [Projects](project-operations.md)

This walkthrough deploys the standard local stack and starts an isolated project. It uses fictional logical hosts and no real credentials.

```mermaid
flowchart LR
    A["1 · Install"] --> B["2 · Configure topology"]
    B --> C["3 · Save keys"]
    C --> D["4 · Deploy compute"]
    D --> E["5 · Deploy services"]
    E --> F["6 · Qualify & work"]
```

## 1. Choose a layout

| All-in-one | Distributed |
| --- | --- |
| One machine: inference, embeddings, Compose and agent | Compute/agent host plus persistent service host |
| Logical host: `local` | Logical hosts: `compute`, `storage` |
| [Single-host TOML](../deployments/harness.single.example.toml) | [Distributed TOML](../deployments/harness.example.toml) |

All hosts run the same Harness revision and share the same **owner-local TOML**. The host ID is selected individually. Harness never logs into remote machines.

## 2. Install prerequisites and Harness

On compute/agent: Linux systemd user services, Python 3.11+, installed Strata with a prepared profile (or an owner-managed inference endpoint), OpenCode V2, nono.

On storage: Python 3.11+, Docker Engine and Compose v2. A single host needs both sets.

```bash
git clone --branch feature/deep-research https://github.com/markushocke/modern_harness.git
cd modern_harness
# This guide follows the feature/deep-research branch; use a reviewed release when available.
python3 -m venv ~/.local/share/modern-harness/venv
source ~/.local/share/modern-harness/venv/bin/activate
```

On **compute / all-in-one** (fresh profile only; preserve an existing reviewed profile):

```bash
pip install '.[worker]'
install -Dm600 deployments/worker/nono-harness-opencode.json \
  ~/.config/nono/profiles/harness-opencode.json
```

On **storage only**:

```bash
pip install .
docker compose version
```

For browser checks install the optional `visual-worker` extra and a supported local Chromium with its native sandbox; see [Vision & browser](vision.md). Optional Funes and Serena are explicitly [provisioned](managed-intelligence-tools.md) during install. No Strata model weights are implicitly downloaded.

## 3. Configure the topology

On the first owner, choose **one** example, not both:

```bash
install -d -m700 ~/.config/modern-harness
install -m600 deployments/harness.example.toml \
  ~/.config/modern-harness/harness.toml
# For all-in-one use deployments/harness.single.example.toml instead.
vi ~/.config/modern-harness/harness.toml
```

For distributed operation, replace the illustrative host names with your privately resolvable addresses. Pick the actual existing model ID and profile. For example, the following snippets belong inside the shared TOML:

```toml
[hosts.compute]
address = "compute.example.internal"
bind = "192.168.10.10" # illustrative; must be assigned to compute

[hosts.storage]
address = "storage.example.internal"
bind = "192.168.10.20" # illustrative; must be assigned to storage

[inference]
profile = "coding-fast" # existing saved profile
model_id = "strata"    # replace with the actual served model ID

[gateway]
intelligence = true
model = "coding"
```

Preserve the other tables from the example. Do not copy duplicate TOML tables. Verify that each address resolves to the intended interface from its consumers. Use a private LAN or VPN with enforced firewall rules; `private_network = true` is an acknowledgement, not a firewall. Do not publish the stack to the Internet.

Copy the edited file privately to each owner, retaining mode `600` and parent directory mode `700`. Never commit the real config. See [networking and ownership](deployment.md#dns-first-host-configuration).

## 4. Set credentials and select hosts

Use independent, strong random secrets for each **purpose**. Enter identical values only where the same credential must be shared. The commands securely prompt without echoing the secret.

| Credential | Compute / agent | Storage / core services |
| --- | :---: | :---: |
| `api` — shared client/service API | ✓ | ✓ |
| `gateway` — scoped registration admin | ✓ | ✓ |
| `project` — independent project admin | ✓ | ✓ |
| `inference` — actual backend credential | ✓¹ | ✓ |

¹ Used by the owner-side diagnostics; configure the same credential in the inference server itself. Other optional service keys are described in [credentials](deployment.md#credentials-not-topology-variables).

On each owner (skip existing valid keys; don't overwrite them):

```bash
harness key set api
harness key set gateway
harness key set project
harness key set inference
```

Set the host identity once on each machine:

```bash
# Compute host
harness deploy use-host compute
# Storage host (run there instead)
harness deploy use-host storage
# For single-host installation: harness deploy use-host local
```

## 5. Deploy in dependency order

**Compute first** (or all-in-one just once):

```bash
strata serve --profile coding-fast --plan # use your saved profile; Strata only
harness deploy plan
harness deploy apply --install
```

**Storage next**, if separate:

```bash
harness deploy plan
harness deploy apply --install
harness deploy doctor
```

Back on compute:

```bash
harness deploy doctor
```

The explicit first `--install` prepares declared optional tools and embedding models, builds/pulls service images. Later ordinary `harness deploy apply` reconciles using existing artifacts. External services are untouched. For restricted Docker hosts or existing deployments see [deployment](deployment.md).

## 6. Start the first project

On the agent host:

```bash
mkdir -p ~/work/demo
harness project create demo --root ~/work/demo
harness project qualify demo
harness project start demo
```

OpenCode runs as a foreground agent; type your objective there. In another terminal:

```bash
harness project status demo
harness project logs demo --follow
```

Stop the project using Ctrl+C in its owner terminal or `harness project stop demo`. No shared services or other projects are stopped. Then export the observed event chain:

```bash
harness project telemetry demo
harness project export demo --out demo-events.zip
```

## Continue

- [Projects and capabilities](project-operations.md) — LAN/Android, goals, tools and reset.
- [Qualification](qualification.md) — actual host, network, package, browser and model checks.
- [Vision & browser](vision.md) — review actual screenshots.
- [CLI reference](cli.md) — day-to-day operations.
