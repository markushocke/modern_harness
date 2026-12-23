# Worker setup

For the one-command direct Strata + OpenCode V2 setup, see [Managed worker](../../docs/worker-managed.md). The manual/swap alternatives below remain available.

The worker executes inference and embedding workloads. It can share the server host or run independently. The server owns persistent knowledge, memory and dashboards.

![Server and worker architecture](../../docs/architecture.svg)

| Server | Worker |
| --- | --- |
| Gateway, knowledge, memory, observability | Inference, embeddings, metrics |
| Stable public-facing API within the trusted network | Replaceable private backend endpoints |
| Durable application data | Model files and runtime configuration |

See [server setup](../server/README.md) and [architecture](../../ARCHITECTURE.md).

## 1. Inference

Recommended: [llama-swap setup](llama-swap/README.md) for automatic exclusive switching between llama.cpp and Strata. The example below is the alternative direct single-backend mode; do not start it alongside llama-swap.

Install a compatible inference backend for your operating system and compute hardware. For llama.cpp, an example native invocation is:

```bash
llama-server --model /path/to/model.gguf \
  --alias local-model --host <worker-bind-address> --port 8080 --metrics
```

Replace the bind address with an interface reachable by the server (including containers in standalone mode). Configure context, acceleration and quantization for the selected model and available resources. For Strata or another compatible backend, configure its OpenAI-compatible endpoint instead. Avoid simultaneous model processes that exceed available accelerator memory.

For direct mode set `GATEWAY_CONFIG=./config/litellm.single.yaml` on the server. Set the server's `INFERENCE_MODEL` to the alias or model ID exposed by that backend and `HARNESS_WORKER_HOST` to its DNS name or IPv4 address (or override `INFERENCE_URL` explicitly).

## 2. Embeddings

From the repository root, using a Python 3.11+ environment:

```bash
python -m venv .venv
source .venv/bin/activate
pip install '.[worker]'
EMBED_MODEL=intfloat/multilingual-e5-large uvicorn modern_harness.embedding:app \
  --host <worker-bind-address> --port 8081
```

The example embedding model and vector dimension must match the server configuration. Check support in your installed FastEmbed version; first use may download model weights. Changing embedding models creates a separate collection; re-index the sources. The knowledge service also uses the private /v1/hybrid-embeddings endpoint. Upgrade server and worker together.

## 3. Monitoring

Install node_exporter (default port 9100) if supported by the host. For NVIDIA hardware, optionally install nvidia_gpu_exporter (9835); other accelerators may use a different exporter. Configure Prometheus targets on the server to match. These exporters are not installed automatically by the server stack.

## 4. Verify

From a trusted client, replacing the example hostname:

```bash
curl -fsS http://worker.example.internal:8080/v1/models
curl -fsS http://worker.example.internal:8081/health
curl -fsS http://worker.example.internal:8081/v1/embeddings \
  -H 'Content-Type: application/json' \
  -d '{"model":"intfloat/multilingual-e5-large","input":"health check"}'
```

Check the returned model ID and embedding dimension, then validate generation and retrieval through the server. Restrict backend and metrics ports to the server and other explicitly trusted clients; do not publish them to the internet.

[Full step-by-step setup](../../docs/setup.md) · [← Server setup](../server/README.md)
