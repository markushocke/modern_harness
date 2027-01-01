# Persistent services

[Setup](../../docs/setup.md) · [Deployment](../../docs/deployment.md) · [CLI](../../docs/cli.md)

**Docker Compose · Knowledge, routing, Gateway and optional research/monitoring**

Use an existing private topology from the setup guide. Select only your actual logical host. Preserve all named volumes and keys on update.

```bash
harness deploy use-host storage
harness deploy plan
harness deploy apply --install
harness deploy doctor
```

For a single-host topology, select `local` instead. See [qualification](../../docs/qualification.md) to verify actual operation.

[Managed worker](../../docs/worker-managed.md) · [Project operations](../../docs/project-operations.md)
