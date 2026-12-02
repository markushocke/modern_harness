# Ubuntu worker
Run llama-server natively with --metrics and --host set to the worker LAN address (or Docker bridge-accessible address). Restrict port 8080 to trusted clients using the host firewall. Start Strata instead if desired; expose its OpenAI-compatible endpoint and change INFERENCE_URL and INFERENCE_MODEL on the server. Never run both on one GPU simultaneously.
Install CPU embeddings with pip install '.[worker]' and start:
```sh
EMBED_MODEL=BAAI/bge-m3 uvicorn modern_harness.embedding:app --host 0.0.0.0 --port 8081
```
Restrict 8081 to the server. Install node_exporter (9100) and nvidia_gpu_exporter (9835) using their upstream releases; restrict both ports. Verify model availability and vector dimension before indexing. First embedding use may download model weights.
