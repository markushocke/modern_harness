# Work on isolated projects

[Home](../README.md) · [Setup](setup.md) · [CLI](cli.md) · [Project reference](project-reference.md)

Each project has its own approved source roots, policy, knowledge generation and event trail. Start and stop projects independently while the model and shared services keep running.

```mermaid
stateDiagram-v2
    [*] --> Stopped: create
    Stopped --> Running: start
    Running --> Stopped: stop / owner exits
    Stopped --> Stopped: edit policy / qualify
    Stopped --> NewGeneration: reset
    NewGeneration --> Stopped
    Stopped --> [*]: delete registration
```

## Upgrade and enroll

Update worker and core service images to the same revision. Set the same independent project administrator key on the Knowledge owner and trusted worker using `harness key set project`. See [Setup](setup.md). Legacy knowledge is not silently imported into project generations.

On the agent host:

```bash
mkdir -p ~/work/demo
harness project create demo --root ~/work/demo
harness project qualify demo
harness project start demo
```

A plain directory is sufficient, or use an existing Git checkout. Add exact extra resources with `--read PATH` or `--write PATH`; overlapping writable project roots are rejected. Work with the repository or folder you actually intend to modify.

## Live sessions and LAN

| Action | Command |
| --- | --- |
| List projects | `harness project list` |
| Start local TUI | `harness project start demo` |
| Start configured LAN session | `harness project start demo --lan` |
| Show status | `harness project status demo` |
| Fresh pairing QR code | `harness project pair demo` |
| Attach another terminal | `harness project attach demo` |
| Stop owner process | `harness project stop demo` |

For LAN, configure the existing private OpenCode listener on the worker; see [LAN setup and TLS](worker-managed.md#optional-opencode-app-lan). Each concurrently open project requires its own free listener port, e.g.:

```bash
mkdir -p ~/work/second
harness project create second --root ~/work/second --port 4098
harness project start second --lan
```

Never grant broader host permissions to resolve denied operations. If a stale owner receipt remains, first establish that its processes and listeners have exited, then:

```bash
harness project recover demo --plan
harness project recover demo --confirm
```

Recovery revokes stale credentials, not running orphan processes. Parallel native inference or cache isolation is not guaranteed by parallel project sessions.

## Project-specific capabilities and Explorer

Create an owner-local `project-tools.local.toml`, for example:

```toml
goal_workflow = true
notes = true
browser_check = true
code_graph = false
semantic_navigation = false
```

Then, with the project stopped:

```bash
harness project capabilities demo
harness project capabilities demo --file project-tools.local.toml
```

The file replaces the **whole** policy; retain existing desired selections. Omitted optional capabilities inherit the deployment policy; unavailable capabilities cannot be enabled. Changing existing public knowledge access requires a generation reset. Git-only tools are unavailable for plain folders.

After enrollment (`qualify` or normal session):

```bash
harness project explorer demo
```

Open the returned URL and paste the short-lived read-only key. Do not share an admin or writer credential. [Knowledge Explorer](knowledge-explorer.md)

## Approved developer tools and public packages

Authorize installed files on the **trusted owner** in the existing topology:

```toml
[agent]
package_sources = ["npm", "pypi"]

[agent.tools]
node = "/usr/bin/nodejs"
python3 = "/usr/bin/python3"
```

Keep other existing agent settings and adjust paths to your actual binaries. In the complete project policy, opt in only to what this project needs:

```toml
tools = ["node", "python3"]
package_sources = ["npm"]
```

```bash
harness project capabilities demo --file project-tools.local.toml
harness project qualify demo --packages
```

Both deployment and project must approve sources. The broker retrieves verified public registry archives, not arbitrary URLs, and does not install or execute them. The sandbox stays network-restricted. [Package limits, offline installation and exact grants](project-reference.md#approved-developer-tools-and-public-packages)

## Goal-oriented project execution (opt-in)

```mermaid
flowchart LR
    O["Objective"] --> P["Plan & critique"]
    P --> M["Milestone"]
    M --> C["Actual checks"]
    C -->|Failed or incomplete| M
    C -->|Supported| F["Final regression"]
    F --> A["Owner review"]
```

Enable `goal_workflow = true` in the complete project policy. Save an owner-local `objective.txt` (up to 4000 characters), for example:

> Build a standalone interactive scene in index.html. It must open directly in a browser without a server; make its controls responsive, keep resources local, and verify render and motion across the timeline.

With the project stopped:

```bash
harness project goal demo --file objective.txt
harness project start demo
```

The model qualifies the objective, criteria and milestones. Where enabled, it may retrieve public evidence for material gaps. Progress and corrective observations persist beyond chat compaction.

```bash
harness project goal demo
harness project goal demo --history
harness project logs demo --component goal
```

The owner can explicitly replace an objective while stopped with `--replace`. Reported milestone completion is advisory; it does not mean the result is correct.

### Measurements during implementation (optional)

Enroll at most three owner-defined recipes to check actual artifacts. Examples:

- A fixed command or JUnit test via an approved executable.
- A deterministic Chromium timeline with local screenshots and numerical measurements.
- One criterion-linked semantic text or screenshot recipe.

```bash
harness project checks demo --file project-checks.local.toml
harness project checks demo
```

The check policy is replaced, not merged. Input digests bind checks to selected files; applicable failures block progress. All enrolled recipes run again at the last milestone. To clear a policy while stopped: `harness project checks demo --clear`.

### Criterion-level semantic artifact review (optional)

Use [Vision & browser](vision.md) for a complete example using actual screenshots and a verified local model alias. A semantic review can identify observed quality issues and recommend corrections, but static views cannot prove continuous physical behavior.

For explicit acceptance of a criterion, stop the project, write a local JSON review with the **actual** criterion ID and an observation, then run:

```bash
harness project goal demo --review-file review.json
```

[Review schema, budgets and evidence contracts](project-reference.md#goal-oriented-project-execution-opt-in)

## Logs and export

```bash
harness project logs demo --follow
harness project logs demo --component research --errors
harness project telemetry demo
harness project export demo --out demo-events.zip
```

The export is project-scoped metadata, not a raw prompt, command or secret dump. See [observability](observability.md) for filters, event-chain diagrams and coverage limitations.

## Quality qualification

With a stopped project:

```bash
harness project qualify demo
# If at least one package source was explicitly approved:
harness project qualify demo --packages
```

This tests actual scoped service and MCP access, configured tool executables and observed telemetry, not a new conversation or coding generation. Browser, vision and backend measurements are separate. [Full acceptance checklist](qualification.md)

## Reset and delete

Use only when the owner wants to discard this project's generation. Export evidence first if it matters.

```bash
harness project stop demo   # if running; wait for stopped
harness project export demo --out demo-before-reset.zip
harness project reset demo --plan
# Review the plan before confirming:
harness project reset demo --confirm
```

| Operation | Preserved | Removed |
| --- | --- | --- |
| Stop | Source and project generation | Active project access |
| Reset | Registered source roots, project ID, shared services/models | Old generation knowledge, runtime state and event trail |
| Delete | Source files, other projects and models | Project registration and generation data |

Preview deletion separately with `harness project delete demo --plan`, confirm only intentionally. Exports, backups and physical native KV-cache contents are outside project reset.

For historical global knowledge, [cold legacy migration](project-reference.md#cold-legacy-migration) is explicit and separate; never wipe shared volumes.

## Repository privacy

Store actual host addresses, model paths, keys, objectives containing private data, captures and event exports outside version control. All examples here are fictional. Use ignored local policy files and the owner's protected configuration directory.

[Detailed project reference](project-reference.md) · [Isolation design](project-isolation.md) · [CLI](cli.md)
