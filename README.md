<div align="center">

<img src="docs/harness.svg" alt="Modern Harness — local AI infrastructure" width="1000">

**Your models. Your projects. Your knowledge.**

[Get started](docs/setup.md) · [Deploy](docs/deployment.md) · [Work on projects](docs/project-operations.md) · [Architecture](ARCHITECTURE.md) · [All documentation](docs/README.md)

</div>

Modern Harness connects local inference, project-scoped knowledge, sandboxed coding agents and evidence-driven verification. Run everything on one Linux machine or separate compute from persistent services. Keep the model and agent you choose; the infrastructure stays yours.

## One task, a complete feedback loop

```mermaid
flowchart LR
    U["Objective"] --> P["Plan & criteria"]
    P --> R["Find relevant evidence"]
    R --> I["Implement"]
    I --> V["Test & inspect"]
    V --> D{"Criteria supported?"}
    D -->|No · correct| I
    D -->|Yes · review| A["Owner acceptance"]
    V -.-> T["Project event trail"]
```

The optional goal workflow maintains the objective, milestones and criteria across sessions. It can use code retrieval, approved public research, executable tests and actual browser screenshots. With opt-in adaptive visual review, the agent selects the current local HTML artifact and representative capture times; Harness snapshots, renders, reviews and gates progress on fresh evidence. Model feedback is advisory; the owner retains final acceptance.

## What you get

| Capability | What it does |
| --- | --- |
| Local inference | One OpenAI-compatible API, using Strata or an existing compatible server |
| Project knowledge | Scoped indexing, hybrid retrieval, explicit notes and reviewed lessons |
| Sandboxed tools | OpenCode in nono, owner-approved MCP and developer tools; optional package broker |
| Research | Opt-in public web/PDF research, source retention and structured assessment |
| Verification | Bounded command/JUnit checks, deterministic browser captures, optional semantic review |
| Observability | Project event chains, exportable traces, metrics and scrape diagnostics |
| Project isolation | Separate generations and credentials; reset a project's data without deleting its sources |

## Architecture

```mermaid
flowchart LR
    subgraph W["Compute / agent owner"]
        A["OpenCode + nono"]
        M["Local inference"]
        E["Embeddings"]
    end
    subgraph S["Persistent service owner"]
        G["Intelligence Gateway"]
        L["LiteLLM"]
        K["Knowledge"]
        Q["Qdrant + SQLite"]
        T["Prometheus"]
    end
    A --> G --> L --> M
    A --> K
    G --> K --> Q
    K --> E
    T -.-> G
    T -.-> K
    T -.-> M
    G -.-> R["Optional public research broker"]
```

The same services can run on a single host. [Explore the architecture →](ARCHITECTURE.md)

## Quick start

> **Prerequisites:** Linux, Python 3.11+, Docker Compose v2 on service hosts, a prepared local model profile or compatible inference endpoint, and OpenCode V2 + nono on the agent host. No public exposure is intended.

On each participating host, in a trusted clone:

```bash
python3 -m venv ~/.local/share/modern-harness/venv
source ~/.local/share/modern-harness/venv/bin/activate
pip install '.[worker]'          # compute / agent host
# pip install .                 # Compose-only host
```

Then follow the **[step-by-step setup](docs/setup.md)** to choose the topology, enter the keys, install the nono profile and deploy services.

Once deployed, on the agent host:

```bash
mkdir -p ~/work/demo
harness project create demo --root ~/work/demo
harness project qualify demo
harness project start demo
```

Use `--lan` for the configured OpenCode app connection. In a second terminal:

```bash
harness project status demo
harness project telemetry demo
harness project export demo --out demo-events.zip
```

Stop the session with Ctrl+C in its owner terminal or `harness project stop demo`. Shared services continue running.

## Documentation

| Start here | Operations | Optional capabilities |
| --- | --- | --- |
| [Installation walkthrough](docs/setup.md) | [CLI by task](docs/cli.md) | [Public research](docs/live-research.md) |
| [Deployment and updates](docs/deployment.md) | [Projects and usage](docs/project-operations.md) | [Knowledge lifecycle](docs/knowledge-lifecycle.md) |
| [Architecture](ARCHITECTURE.md) | [Qualification & troubleshooting](docs/qualification.md) | [Vision & semantic review](docs/vision.md) |
| [Configuration examples](deployments/harness.example.toml) | [Telemetry & export](docs/observability.md) | [Long context](docs/long-context.md) |

[Documentation index](docs/README.md) · [Implementation status and remaining acceptance](IMPLEMENTATION_PLAN.md)

> **Status:** Active development, single-tenant private deployments. APIs, project lifecycle, research, diagnostics and review workflows are implemented. Actual backend capacity, full audit coverage, browser/agent compatibility, multimodal quality and comparative outcomes must be measured on each installation. No automatic guarantee of result quality or native KV-cache isolation.
