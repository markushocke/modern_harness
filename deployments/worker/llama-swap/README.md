# Exclusive inference switching (optional)

[Setup](../../../docs/setup.md) · [Deployment](../../../docs/deployment.md) · [Concurrency](../../../docs/strata-concurrency.md)

**Alternative, owner-managed backend.** The standard topology uses direct Strata; use this guide only when exclusive switching is required.

```mermaid
flowchart LR
    R["Private API routing"] --> S["llama-swap"]
    S -->|"One backend at a time"| A["llama.cpp"]
    S -->|"One backend at a time"| B["Strata"]
```

[llama-swap](https://github.com/mostlygeek/llama-swap) owns the foreground processes. It selects a backend from the request model ID, stops the previous backend and starts the requested one. No custom lifecycle daemon. Do not configure concurrent groups or run unmanaged copies of the backends on the same accelerator.

## 1. Install

Install llama.cpp, Strata and llama-swap from their upstream releases for your operating system and hardware. Download model weights and complete any backend-specific setup/calibration first. Record the versions you tested.

- [llama.cpp releases](https://github.com/ggml-org/llama.cpp/releases)
- [Strata releases](https://github.com/Niko1221/Strata/releases)
- [llama-swap releases](https://github.com/mostlygeek/llama-swap/releases)

Use a llama-swap release supporting environment macros, useModelName, globalTTL and unloadTimeout.

## 2. Prepare Strata

Use the installed Strata CLI's profile commands (`strata profile --help` and `strata serve --help`) to create or import a saved profile named coding-fast from your working model configuration. Set the profile's bind address to 127.0.0.1, port to 8083 and disable lazy loading for a predictable readiness check. Use foreground serving, not background launch. Check the plan:

```bash
strata serve --profile coding-fast --plan
strata serve --profile coding-fast
```

In another terminal, confirm `curl -fsS http://127.0.0.1:8083/health` and `curl -fsS http://127.0.0.1:8083/v1/models`. Record the actual ID in STRATA_MODEL_ID. If your local upstream requires its own API key, configure compatible upstream authentication before testing the proxy. The supplied example assumes unauthenticated loopback upstreams. Stop the foreground process and verify it releases compute memory.

## 3. Configure and run llama-swap

From this directory:

```bash
mkdir -p ~/.config/modern-harness
cp config.example.yaml ~/.config/modern-harness/llama-swap.yaml
cp worker.env.example ~/.config/modern-harness/worker.env
chmod 600 ~/.config/modern-harness/worker.env
```

Edit worker.env: executable/model paths, profile, context, actual model ID and a random inference API key shared with the server. WORKER_BIND must be reachable by the server (for standalone Docker, use a bridge-reachable host interface). Keep 8082 and 8083 loopback-only. Adapt context and acceleration flags; no specific accelerator is required by the architecture.

```bash
set -a
. ~/.config/modern-harness/worker.env
set +a
llama-swap --config ~/.config/modern-harness/llama-swap.yaml \
  --listen "${WORKER_BIND}:8080"
```

Verify both aliases using /v1/models and sequential chat requests through port 8080 with Authorization: Bearer followed by INFERENCE_API_KEY. Check /running locally and process/device memory after each request. The idle TTL is 900 seconds; KV cache is lost on a swap. Avoid alternating models within an agent session.

## 4. Optional Linux service

Install the binary at ~/.local/bin/llama-swap or adjust ExecStart. Stop the foreground instance first.

```bash
mkdir -p ~/.config/systemd/user
cp llama-swap.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now llama-swap
journalctl --user -u llama-swap -f
```

For unattended boot without login, configure user lingering if appropriate. On other platforms use the native service manager with equivalent process ownership and graceful shutdown. Do not run a separate auto-start service for either backend.

## 5. Acceptance

Run the [step-by-step checks](../../../docs/setup.md), including model switching in both directions, streaming, tool calls and idle unloading. Check that Strata's child engine exits when its foreground process terminates; validate this on the installed version. Prometheus must scrape llama-swap's own /metrics, never an upstream path that could wake or swap an engine. Backend-specific metrics are optional and must be collected without triggering loads.
