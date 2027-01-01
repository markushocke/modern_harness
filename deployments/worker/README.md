# Compute & agent owner

[Setup](../../docs/setup.md) · [Deployment](../../docs/deployment.md) · [CLI](../../docs/cli.md)

**Linux user services · local inference, embeddings and sandboxed OpenCode**

Prepare an installed backend profile, nono and OpenCode first. Start a registered project after deployment; no shared service is launched by the sandbox.

```bash
harness deploy use-host compute
harness deploy plan
harness deploy apply --install
harness deploy doctor
```

For a single-host topology, select `local` instead. See [qualification](../../docs/qualification.md) to verify actual operation.

[Managed worker](../../docs/worker-managed.md) · [Project operations](../../docs/project-operations.md)
