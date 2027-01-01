# Practical qualification

[Docs](README.md) · [Deployment](deployment.md) · [Vision](vision.md) · [Observability](observability.md)

A running container is not proof of a functioning AI workflow. Check each layer before starting a substantial project.

```mermaid
flowchart LR
    D["Services & DNS"] --> T["Scrape targets"]
    T --> S["Project sandbox / MCP"]
    S --> P["Optional package broker"]
    P --> B["Real browser"]
    B --> V["Local vision grounding"]
    V --> A["Normal task + owner review"]
```

## 1. Network and service health

On **each owner**:

```bash
harness deploy status
harness deploy doctor
```

Healthy HTTP endpoints, current applied configuration and actual scrape status matter. Internal-only services are inspected on their owner, not published. Prometheus uses `/-/ready`, not `/health`.

If services are healthy inside Compose but external health checks fail, compare the actual advertised DNS name and its known private IP:

```bash
curl --noproxy '*' -v --max-time 5 http://storage.example.internal:8001/health
curl --noproxy '*' -v --max-time 5 http://192.168.10.20:8001/health
curl --noproxy '*' -fsS http://storage.example.internal:9090/-/ready
```

Use real local configuration values, not the illustrative addresses above.

| Symptom | Next check |
| --- | --- |
| IP works, name fails | DNS/address mapping on each consumer; correct advertised host name |
| Both fail | Selected bind, local interface, published port and firewall |
| Service healthy, Prometheus no data | Active target jobs/URLs and real scrape health, then Grafana datasource |
| Host identity ambiguous | `harness deploy use-host <logical-id>` |
| Private configuration directory refused | Verify owner, use `chmod 700 ~/.config/modern-harness`; keep keys mode 600 |
| Missing recent CLI command | Check repository revision, active venv, installed package, and `harness --help` |

A hostname can resolve locally to loopback even when a private IP binding is correct; don't solve this by opening public listeners. An ordinary reconciliation may keep a running inference server; restart it explicitly if service-specific configuration changed and verification shows the old process remains.

## 2. Scoped worker and package broker

With a stopped project on the agent owner:

```bash
harness project qualify demo
# Opt-in only, with an approved source in both policies:
harness project qualify demo --packages
# With adaptive_visual enabled and idle inference:
harness project qualify demo --vision --idle-confirmed
```

This uses real nono, denied-IPC/private-file canaries, scoped Knowledge/Gateway, MCP stdio and installed executable probes. Package qualification retrieves one pinned small public archive per approved registry without executing it. Vision qualification requires two actual native-sandboxed Chromium captures inside nono, randomized image grounding through the scoped model route and corresponding browser/grounding events. It does not certify artifact quality. The report identifies the qualification session and observed event correlation. Missing observations or gaps produce incomplete status.

## 3. Native browser

```bash
harness project browser-check demo --browser /path/to/chromium \
  --entry index.html --times-ms 0 1000 2000 3000
```

Requires a real local HTML artifact and installed Chromium/Playwright. Nono and the native browser sandbox stay active. It checks rendering, resource/script faults, timing and available WebGL, not anatomy, physics or correctness of continuous motion. [Browser setup](vision.md).

## 4. Local image grounding

When inference is idle:

```bash
harness inference vision-check --alias coding --idle-confirmed
```

Change `coding` to an actual configured multimodal alias. Two different fresh images contain randomized known visual facts; passing both is evidence that images reached the actual model through the Gateway. It does not show domain accuracy.

## 5. Native capacity (optional maintenance)

Run on the inference owner, only with adequate resources and idle-confirmed backend:

```bash
harness inference capacity
harness inference queue-check --idle-confirmed --concurrency 4 --out queue.json
harness inference context-check --idle-confirmed --input-bytes 64000 --out context.json
```

Increase loads gradually. These are diagnostic requests, not a benchmark operating mode. Native scheduling, fairness, maximum context and KV isolation are not established by the HTTP results. [Long context](long-context.md) · [Concurrency](strata-concurrency.md)

## 6. Normal task and evidence

Start the normal project and exercise real coding calls, tools, any LAN attachment and explicitly approved research. Review its actual artifact and the event export.

```bash
harness project start demo
# In another terminal:
harness project telemetry demo
harness project export demo --out demo-events.zip
```

| Evidence | Status to look for |
| --- | --- |
| Services | Ready, current topology |
| Prometheus | Expected target inventory, `up` |
| Worker / broker | Qualification `passed`, no known gaps |
| Browser | Actual fresh capture; no launch/script errors |
| Vision | `image_grounding_verified: true` |
| Artifact | Relevant criteria, observed corrections and independent owner acceptance |

Never equate the randomized image probe or simulated integration tests with an improvement in the generated artifact.
