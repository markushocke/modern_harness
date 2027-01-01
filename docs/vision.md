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

Inspect the capture manifest, frames, browser errors and WebGL status. Each capture gives Chromium a private, disposable HOME/XDG/Chrome config directory under the already writable capture output; Crashpad state never requires a broader project config or host home grant. Vision qualification reports a bounded browser launch category (for example, crash database initialization, native namespace, or shared-library failure) without exporting raw browser stderr. Secure browser launch may fail because of local kernel, AppArmor or packaging constraints; correct those with a supported local configuration, never a no-sandbox fallback.

## 3. Adaptive visual loop (recommended for changing HTML artifacts)

Enable this in the **complete** owner-local project policy (retain your other tools and settings):

```toml
goal_workflow = true
browser_check = true
adaptive_visual = true
```

Chromium must be approved by both the deployment and the project, and the configured coding model must genuinely support images. While stopped:

```bash
harness project capabilities demo --file project-tools.local.toml
harness project qualify demo --vision --idle-confirmed
harness project goal demo --file objective.txt
harness project start demo
```

The qualification renders two randomized local challenges under nono **and** Chromium's native sandbox, verifies fresh screenshot identities, and sends the actual captures to the scoped configured model. Both browser captures, model grounding, existing IPC canaries and audit telemetry must pass. It does not evaluate the project artifact or certify semantic quality.

The ordinary goal workflow derives a descriptive vision, coherent design, criteria and milestones. For required visual criteria and final visual regression, the client chooses a fresh `goal_progress.visual_plan` from the implementation: the local HTML entry, all local dependencies (up to 32 regular non-hidden files, 8 MiB each, 32 MiB total), and 1–3 representative times within 0–60 seconds. No project-specific paths or times are preconfigured. Harness copies only these inputs into a fresh private staging directory, checks input identities before/after, uses the approved native-sandboxed browser, and submits screenshot evidence to the local reviewer. The reviewer returns criterion-linked observations and corrections; positive findings receive an independent skeptical second review. Failed or missing evidence blocks reported progress. The client must correct the artifact or collect meaningful additional evidence.

Adaptive review reserves one semantic check slot and 150 seconds of the 240-second suite budget; it cannot be combined with a fixed semantic recipe. Existing fixed functional checks can coexist within the remaining budget. No new nono permission, external browsing, host IPC, arbitrary command, model alias or public upload is granted. Artifacts and screenshots are transient; durable records contain bounded findings and digests, not screenshot bytes. Keep secrets out of the selected artifact tree. Same-UID observations are not tamper-proof host attestation. Timed frames do not prove smooth animation or interactivity; interactive camera paths, non-HTML artifacts and broader semantic quality need separate verification. Improvement over a stock client must be measured on actual tasks.

## 4. Alternative: enroll a fixed semantic screenshot recipe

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

## 5. Interpret the result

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
