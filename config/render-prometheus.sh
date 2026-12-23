#!/bin/sh
# Prometheus does not expand environment variables in its YAML.
set -eu
host=${HARNESS_WORKER_HOST:-host.docker.internal}
metrics=${HARNESS_INFERENCE_METRICS_PATH:-/metrics}
case "$host" in
    ''|*[!a-zA-Z0-9._-]*) echo 'HARNESS_WORKER_HOST must be a DNS name or IPv4 address' >&2; exit 1 ;;
esac
case "$metrics" in
    /*) ;;
    *) echo 'HARNESS_INFERENCE_METRICS_PATH must start with /' >&2; exit 1 ;;
esac
case "$metrics" in
    *[!a-zA-Z0-9/._-]*) echo 'Invalid HARNESS_INFERENCE_METRICS_PATH' >&2; exit 1 ;;
esac
sed -e "s|__HARNESS_WORKER_HOST__|$host|g" \
    -e "s|__HARNESS_INFERENCE_METRICS_PATH__|$metrics|g" \
    /etc/prometheus/prometheus.template.yml > /tmp/modern-harness-prometheus.yml
exec /bin/prometheus "$@"
