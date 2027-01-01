# Browser & multimodal review

[Docs](README.md) · [Setup](setup.md) · [Projects](project-operations.md) · [Qualification](qualification.md)

Image understanding, actual rendering and functional correctness are distinct. Use the existing coding model if it genuinely supports images; an additional model is optional.

```mermaid
flowchart TD
    A["Local HTML / artifact"] --> B["Chromium + native sandbox + nono"]
    B --> F["Fresh time-sampled frames"]
    F --> G["Scoped Gateway reviewer"]
    G --> M["Local multimodal alias"]
    M --> R["Criterion findings"]
    R -->|Defect or unobservable| C["Correction / missing evidence"]
    C --> A
    R -->|Supported| Q["Skeptical second review + owner acceptance"]
```

## 1. Choose a vision route

### Option A — same multimodal model

Keep the existing `coding` alias. Enable image input using the actual inference runtime's supported configuration; Strata or GGUF models may need a compatible installed projector and image encoder. Keep the existing context and device configuration unless qualification supports changes.

Check runtime capabilities, then when idle:

```bash
harness inference vision-check --alias coding --idle-confirmed
```

Require `image_grounding_verified: true`. `domain_quality_verified` remains false: the probe tests grounding, not the quality of the actual artifact.

### Option B — independent local model

Set up the external compatible inference server yourself and keep it authenticated and on a private network. Harness will not download, start or update it. In the shared topology:

```toml
[vision]
alias = "vision"
model_id = "local-vision" # exact actual API ID

[placement.vision]
host = "compute"
runtime = "external"
url = "http://192.168.10.10:8090" # illustrative RFC1918 endpoint
```

This requires managed routing and Intelligence Gateway. The endpoint must be a specific private IPv4 root URL, not a public URL, DNS override or loopback. HTTP requires acknowledged private networking and an actual firewall; use verified HTTPS if applicable.

On the routing owner:

```bash
harness key set vision
harness deploy apply
```

Use the same credential in the external service's protected configuration. Reconcile all affected owners; rebuild updated Harness images if needed. No vision key is given to the worker or agent. Then:

```bash
harness inference vision-check --alias vision --idle-confirmed
```

## 2. Prepare and verify actual Chromium

On the agent owner in the Harness venv:

```bash
pip install '.[worker,visual-worker]'
python -m playwright install --with-deps chromium
```

Run installs explicitly as the owner; OS dependency installation may request system administration. Use an installed browser that supports sandboxed headless operation; select its actual executable. Do not bypass its native sandbox. Approve the exact browser path and required read-only dependencies in the existing topology.

```toml
[agent.tools]
chromium = "/path/to/installed/chromium"
```

With a stopped project containing `index.html`:

```bash
harness project browser-check demo \
  --entry index.html \
  --browser /path/to/installed/chromium \
  --times-ms 0 1000 2000 3000
```

Inspect the capture manifest, frames, browser errors and WebGL status. Secure browser launch may fail because of local kernel, AppArmor or packaging constraints; correct those with a supported local configuration, never a no-sandbox fallback.

## 3. Enroll a semantic screenshot recipe

In the complete owner project capability file, enable:

```toml
goal_workflow = true
browser_check = true
tools = ["chromium"] # include other owner-approved tools needed by the task
```

In `project-checks.local.toml`:

```toml
[[recipes]]
id = "appearance"
kind = "semantic"
methods = ["visual"]
phase = "milestone"
inputs = ["index.html"]
entry = "index.html"
times_ms = [1000, 2000, 3000]
vision_alias = "coding" # or "vision", after the actual image probe
timeout_seconds = 150
```

List all relevant artifact dependencies in `inputs`. Enroll while stopped:

```bash
harness project capabilities demo --file project-tools.local.toml
harness project goal demo --file objective.txt
harness project checks demo --file project-checks.local.toml
harness project start demo
```

Use `--replace` for an intentional objective replacement. The model reviews fresh images against the goal's required criteria. Timed frames are sampled observations, not proof of continuous motion. For a numerical timeline, owner-enrolled command, or text inspection recipe see [check recipe examples](project-reference.md#measurements-during-implementation-optional).

## 4. Interpret the result

| Finding | Meaning | Next action |
| --- | --- | --- |
| `supported` | Observed evidence supports the criterion | Skeptical follow-up, final checks, owner assessment |
| `revise` | Concrete discrepancy observed | Change the artifact and collect fresh evidence |
| `unobservable` | Criterion not established by available evidence | Supply a relevant measurement or view |

```bash
harness project goal demo
harness project goal demo --history
harness project logs demo --component goal
```

Reviewers use only enrolled inputs and exact criterion/evidence IDs. Missing/invalid evidence and unchanged negative repeats cannot advance a gated milestone. Source files and screenshot bytes are transient review evidence, not indexed or sent to public research. A passing result is advisory, not a proof of runtime quality or owner acceptance.

[Complete semantic review contract](project-reference.md#criterion-level-semantic-artifact-review-optional)
