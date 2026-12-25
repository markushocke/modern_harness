#!/bin/sh
# One-time configuration for a direct Strata deployment; never overwrite .env.
set -eu
if [ "$#" -lt 3 ] || [ "$#" -gt 4 ]; then
    echo "Usage: sh deployments/server/init-env.sh WORKER_HOST INFERENCE_MODEL BIND_IP [SERVER_HOST]" >&2
    exit 2
fi
cd "$(dirname "$0")/../.."
if [ -e .env ] || [ -L .env ]; then
    echo '.env already exists; edit it instead (see deployments/server/README.md).' >&2
    exit 1
fi
host=$1 model=$2 bind=$3 server=${4:-host.docker.internal}
case "$host" in
    ''|*[!a-zA-Z0-9._-]*) echo 'Expected worker DNS name or IPv4 address' >&2; exit 2 ;;
esac
case "$server" in
    ''|*[!a-zA-Z0-9._-]*) echo 'Expected server DNS name or IPv4 address' >&2; exit 2 ;;
esac
case "$model" in
    ''|*[!a-zA-Z0-9._:/-]*) echo 'Expected actual Strata model ID' >&2; exit 2 ;;
esac
case "$bind" in
    ''|*[!0-9.]*) echo 'Expected server IPv4 bind address' >&2; exit 2 ;;
esac
harness_key=$(openssl rand -hex 32)
grafana_key=$(openssl rand -hex 32)
gateway_admin_key=$(openssl rand -hex 32)
# Reuse an existing backend key if supplied; otherwise create a separate one.
inference_key=${INFERENCE_API_KEY:-$(openssl rand -hex 32)}
case "$inference_key" in
    ''|*[!a-zA-Z0-9._-]*) echo 'Use a shell-safe inference key or edit .env privately' >&2; exit 2 ;;
esac
umask 077
set -C
cat > .env <<ENV
BIND_IP=$bind
HARNESS_WORKER_HOST=$host
HARNESS_SERVER_HOST=$server
HARNESS_API_KEY=$harness_key
HARNESS_GATEWAY_ADMIN_KEY=$gateway_admin_key
GRAFANA_PASSWORD=$grafana_key
GATEWAY_CONFIG=./config/litellm.single.yaml
INFERENCE_MODEL=$model
INFERENCE_API_KEY=$inference_key
HARNESS_INFERENCE_METRICS_PATH=/metrics/prometheus
EMBED_MODEL=intfloat/multilingual-e5-large
EMBED_DIM=1024
MCP_ALLOWED_HOSTS=
MCP_ALLOWED_ORIGINS=
ENV
echo 'Created private .env. Ensure INFERENCE_API_KEY matches the backend if authentication is enabled.'
echo 'Verify the bind address, actual model ID and Strata metrics endpoint before starting.'
