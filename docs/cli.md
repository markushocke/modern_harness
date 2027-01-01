# CLI by task

[Docs](README.md) · [Setup](setup.md) · [Deploy](deployment.md) · [Projects](project-operations.md)

Choose the machine that owns the operation. Examples assume the matching Harness revision and activated venv.

## Deployment — on each service owner

| Goal | Command |
| --- | --- |
| Select local host | `harness deploy use-host compute` |
| Preview topology | `harness deploy plan` |
| Save independent credential | `harness key set project` |
| First deployment / rebuild | `harness deploy apply --install` |
| Reconcile existing artifacts | `harness deploy apply` |
| Health + scrape targets | `harness deploy doctor` |
| Native/Compose status | `harness deploy status` |
| Read service logs | `harness deploy logs gateway` |
| Start a stopped service | `harness deploy start inference` |
| Explicitly restart service | `harness deploy restart inference --allow-disruption` |
| Explicitly stop service | `harness deploy stop inference --allow-disruption` |
| Stop owned stack, preserve volumes | `harness deploy down` |

Choose your actual service ID and stop affected project sessions first. `--allow-disruption` acknowledges dependent services; it does not cascade restarts. A managed stack does not imply a public network endpoint.

## Project lifecycle — on the agent owner

```bash
harness project create demo --root ~/work/demo
harness project capabilities demo
harness project qualify demo
harness project start demo
```

| As needed | Command |
| --- | --- |
| Show registered projects | `harness project list` |
| Inspect running session | `harness project status demo` |
| LAN mode instead of TUI | `harness project start demo --lan` |
| Pair/attach to LAN | `harness project pair demo` / `harness project attach demo` |
| Stop owned session | `harness project stop demo` |
| Change port while stopped | `harness project set-port demo 4098` |
| Inspect read-only Knowledge | `harness project explorer demo` |
| Replace owner policy (stopped) | `harness project capabilities demo --file project-tools.local.toml` |
| Set durable objective (stopped) | `harness project goal demo --file objective.txt` |
| Inspect objective & criteria | `harness project goal demo` |
| Enroll checks (stopped) | `harness project checks demo --file project-checks.local.toml` |
| Inspect check policy | `harness project checks demo` |
| Remove check policy (stopped) | `harness project checks demo --clear` |

## Qualification — owner-side maintenance

| Check | Command |
| --- | --- |
| Sandbox, server and MCP | `harness project qualify demo` |
| Approved public registry archives | `harness project qualify demo --packages` |
| Chromium → model grounding inside nono (idle; adaptive_visual) | `harness project qualify demo --vision --idle-confirmed` |
| Real local rendering | `harness project browser-check demo --browser /path/to/chromium` |
| Explicit model image grounding (idle) | `harness inference vision-check --alias coding --idle-confirmed` |
| Native context metadata (inference owner) | `harness inference capacity` |
| Concurrent requests (idle; diagnostic) | `harness inference queue-check --idle-confirmed --concurrency 4` |
| Context recall (idle; diagnostic) | `harness inference context-check --idle-confirmed --input-bytes 64000` |

Choose the actual configured multimodal alias and browser path. Qualify, browser capture and model-maintenance calls are distinct checks; [what each proves](qualification.md).

## Observability

```bash
harness project logs demo --follow
harness project logs demo --component research --errors
harness project telemetry demo
harness project export demo --out demo-events.zip
```

More filters and session correlation in [Observability](observability.md).

## Explicit maintenance — stopped project only

| Preview first | Confirm only after inspection |
| --- | --- |
| `harness project reset demo --plan` | `harness project reset demo --confirm` |
| `harness project delete demo --plan` | `harness project delete demo --confirm` |
| `harness project recover demo --plan` | `harness project recover demo --confirm` |

Export before reset/delete if evidence matters. Recover only after verifying the previous owner's children/listeners have exited. Shared infrastructure and source files are preserved. [Migration and reset details](project-reference.md#reset-and-delete)

## Legacy clients

The OpenAI-compatible Gateway exposes `/v1` for existing applications. Legacy `harness work`, global `harness search` and global knowledge commands remain for older unscoped workflows — they are not the project-scoped Knowledge Explorer or generation reset. Start enrolled projects via `harness project start`.

Use `harness --help` and `harness project --help` for the installed version's exact commands.
