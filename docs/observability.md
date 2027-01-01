# Observability & event export

[Docs](README.md) · [Projects](project-operations.md) · [Qualification](qualification.md)

Two different observation layers answer different questions. Use both.

| Prometheus / Grafana | Project event chain |
| --- | --- |
| Health, counters, durations, rates | Who invoked which observed tool/stage, when and under which project session |
| Low-cardinality shared service metrics | Project/generation/session/trace/span correlation |
| Operational trend and scrape health | Metadata-only portable JSONL or ZIP evidence |
| Optional dashboard | Owner-side logs, telemetry and export |

```mermaid
flowchart TD
    O["Project session"] --> H["OpenCode hook"]
    O --> N["nono audit"]
    H --> M["Managed MCP"]
    H --> G["Gateway request"]
    M --> K["Knowledge API"]
    M --> P["Package broker"]
    M --> B["Browser / verification"]
    G --> R["Public research"]
    G --> I["Inference observations"]
    K --> J["Generation event store"]
    P --> J
    B --> J
    R --> J
    I --> J
    N --> J
    H --> J
    J --> E["JSONL / ZIP export"]
```

The diagram shows observation sources, not a promise of exact parent links at every boundary. Project/session correlation is distinct from exact tool-call correlation.

## Watch a project

```bash
harness project logs demo --follow
harness project logs demo --component research --errors
harness project logs demo --stage bash --errors
harness project telemetry demo
harness project telemetry demo --producer opencode_hook
```

For a reported session/trace UUID:

```bash
harness project telemetry demo --session SESSION_UUID
harness project logs demo --trace TRACE_UUID
harness project export demo --session SESSION_UUID --out events.zip
harness project export demo --format jsonl --out events.jsonl
```

Replace placeholders with actual owner-visible IDs. Export filenames must not exist. ZIP includes a manifest with version/configuration metadata, hashes and coverage limitations. Reports group producer, component, stage, outcome and sample timing (p50/p95 when available). Avoid adding overlapping observation layers as distinct calls.

## Prometheus and Grafana

Select optional monitoring services in the topology; see [deployment](deployment.md#optional-monitoring).

```bash
harness deploy doctor
curl --noproxy '*' -fsS http://storage.example.internal:9090/-/ready
curl --noproxy '*' -fsS 'http://storage.example.internal:9090/api/v1/targets?state=active'
```

For managed Prometheus, `prometheus_scrapes.status` must be `passed`, including expected inference, Gateway and Knowledge targets. A ready Prometheus process with missing/down targets does not pass. Use the actual external Grafana URL/port and Prometheus datasource; external dashboard configuration remains the owner's responsibility.

## Privacy and gaps

No raw prompts, hidden reasoning, tool arguments/results, source contents or credentials are designed into the metadata export. Raw native audit files may contain additional sensitive details and are not exported. Treat exported logs as private nonetheless. Journal retention, interrupted runs, missing hooks and unavailable schemas are explicit gaps, not successful observations.

Native syscalls, OpenCode-to-MCP exact call IDs, SearXNG internals and native inference queues/cache are not comprehensively observed. See [internal tool telemetry contract](project-reference.md#internal-tool-telemetry).
