"""One configuration, explicit local application and non-destructive migration."""
import json
import os
import sys
from pathlib import Path
from urllib.parse import urlsplit

import tomlkit

from . import credentials
from .deployment_model import Topology, config_dir, default_path, load_topology, local_host
from .deployment_render import render
from .deployment_runtime import Controller, private_dir
from .worker_config import load_legacy_config


KEYS = {"api": "HARNESS_API_KEY", "inference": "INFERENCE_API_KEY", "vision": "VISION_API_KEY", "gateway": "HARNESS_GATEWAY_ADMIN_KEY", "project": "HARNESS_PROJECT_ADMIN_KEY",
        "research": "HARNESS_RESEARCH_KEY", "review": "HARNESS_REVIEW_KEY", "grafana": "GRAFANA_PASSWORD",
        "qdrant": "QDRANT_API_KEY"}


def configure(sub):
    deploy = sub.add_parser("deploy", help="Plan and manage the local part of a topology")
    commands = deploy.add_subparsers(dest="deploy_cmd", required=True)
    for name in ("plan", "render", "apply", "down", "status", "doctor", "logs", "use-host", "migrate-worker",
                 "start", "stop", "restart", "migration-plan", "retire-legacy"):
        p = commands.add_parser(name)
        if name != "migrate-worker":
            p.add_argument("--config")
        if name not in ("migrate-worker", "use-host"):
            p.add_argument("--host", help="Logical identity of THIS machine (not a remote target)")
        if name in ("render", "apply"):
            p.add_argument("--source", help="Path to local Harness checkout")
        if name == "render":
            p.add_argument("--output", required=True)
        if name == "apply":
            p.add_argument("--install", action="store_true", help="Explicitly install declared agent tools/models and pull/build Compose images")
            p.add_argument("--adopt-existing", action="store_true", help="Explicit adoption of matching legacy services after migration-plan")
        if name in ("logs", "start", "stop", "restart"):
            p.add_argument("service")
        if name in ("stop", "restart"):
            p.add_argument("--allow-disruption", action="store_true")
        if name == "migration-plan":
            p.add_argument("--scan-compose", action="store_true", help="Inspect this project's Docker labels even on a native-only host")
        if name == "retire-legacy":
            p.add_argument("--container", action="append", default=[], help="Exact ID from migration-plan; repeatable")
            p.add_argument("--native", action="append", default=[], help="Harness-owned legacy logical service; repeatable")
            p.add_argument("--confirm", action="store_true")
        if name == "use-host":
            p.add_argument("name")
        if name == "migrate-worker":
            p.add_argument("--from", dest="legacy", default=str(config_dir() / "worker.toml"))
            p.add_argument("--output", default=str(default_path()))
            p.add_argument("--worker-address", required=True)
            p.add_argument("--worker-bind", help="Optional IPv4/DNS override; defaults to worker address")
            p.add_argument("--server-address", required=True)
            p.add_argument("--server-bind", help="Optional IPv4/DNS override; defaults to server address")
            p.add_argument("--project", required=True, help="Existing Compose project name")
            p.add_argument("--fresh", action="store_true", help="New empty deployment, not existing volumes")
            p.add_argument("--allow-strata-wildcard", action="store_true")
    key = sub.add_parser("key", help="Store a host-local credential without putting it into TOML")
    actions = key.add_subparsers(dest="key_cmd", required=True)
    action = actions.add_parser("set")
    action.add_argument("name", choices=KEYS)
    importer = actions.add_parser("import-env", help="Import only known literal keys; never execute .env")
    importer.add_argument("file")
    importer.add_argument("--only", nargs="+", choices=KEYS, required=True,
                          help="Select only credentials needed on this machine")


def migrate(args):
    legacy = load_legacy_config(args.legacy)
    old = legacy.model_dump(mode="json", exclude_none=True)
    backend = old["inference"]
    inf_url = urlsplit(backend.pop("url"))
    emb = old["embedding"]
    if not emb.pop("enabled"):
        raise ValueError("Legacy embedding is disabled; explicitly place the external embedding API in the new TOML")
    emb.pop("endpoint", None)
    emb.pop("bind")
    ep = emb.pop("port")
    # Match the existing server URLs; do not silently replace TLS/custom routes.
    g = urlsplit(legacy.server.gateway)
    k = urlsplit(legacy.server.knowledge)
    if any(u.scheme != "http" or u.hostname != args.server_address for u in (g, k)) or g.path != "/v1" or k.path not in ("", "/"):
        raise ValueError("Legacy gateway/knowledge URLs are customized; manually place external endpoints or specify matching server address")
    placement = {"agent": "worker", "inference": {"host": "worker", "port": inf_url.port or 8080},
                 "embedding": {"host": "worker", "port": ep},
                 "qdrant": {"host": "server", "existing_volume": not args.fresh},
                 "knowledge": {"host": "server", "port": k.port or 8001, "existing_volume": not args.fresh},
                 "routing": "server", "gateway": {"host": "server", "port": g.port or 4000}}
    if backend["backend"] != "strata":
        placement["inference"] = {"host": "worker", "runtime": "external", "url": legacy.inference.url}
    if args.allow_strata_wildcard:
        backend["allow_wildcard_listener"] = True
    exporters = {}
    for n, exporter in old["monitoring"].items():
        if exporter["enabled"]:
            placement[n] = {"host": "worker", "port": urlsplit(exporter["url"]).port}
            exporters[n] = {"executable": exporter["executable"], "args": [a for a in exporter["args"] if not a.startswith("--web.listen-address")]}
    intel = old["intelligence"]
    if legacy.intelligence.lifecycle.research:
        broker = intel["lifecycle"]["research"].pop("broker")
        placement["research"] = {"host": "server", "runtime": "external", "url": broker}
    data = {"deployment": {"project": args.project, "private_network": True},
            "hosts": {"worker": {"address": args.worker_address},
                      "server": {"address": args.server_address}},
            "placement": placement, "inference": backend, "embedding": emb,
            "gateway": {"model": legacy.server.model, "intelligence": legacy.server.intelligence,
                        "aliases": {legacy.server.model: legacy.inference.model_id}},
            "agent": old["agent"], "intelligence": intel, "workspaces": old["workspaces"], **exporters}
    for host, override in (("worker", args.worker_bind), ("server", args.server_bind)):
        if override is not None:
            data["hosts"][host]["bind"] = override
    Topology.model_validate(data)
    output = Path(args.output).expanduser()
    output.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with os.fdopen(os.open(output, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600), "w") as f:
        f.write(tomlkit.dumps(data))
    return {"created": str(output), "legacy_unchanged": args.legacy,
            "review": "Verify model aliases, exact Compose project/volume names, optional monitoring/research and firewall before apply"}


def announce_deployment(phase, rows):
    labels = {"start": "start", "stop_and_restart": "stop and restart (changed configuration)",
              "keep_running": "keep running", "reconcile": "reconcile (Compose keeps or recreates as needed)",
              "leave_untouched": "leave untouched", "started": "started", "restarted": "stopped and restarted",
              "recreated": "recreated", "kept_running": "still running (same service/container)",
              "not_observed_running": "not observed running"}
    print(f"Deployment {phase} (local host):", file=sys.stderr, flush=True)
    for row in rows:
        state = row.get("state", "running" if row.get("active") else "unknown")
        print(f"  {row['service']}: {state} -> {labels[row['action']]}", file=sys.stderr, flush=True)


def run(args):
    if args.cmd == "key":
        if args.key_cmd == "set":
            credentials.save_key(KEYS[args.name])
        else:
            print(json.dumps(credentials.import_env(args.file, [KEYS[n] for n in args.only]), indent=2))
        return 0
    command = args.deploy_cmd if args.cmd == "deploy" else ("apply" if args.cmd == "up" else args.cmd)
    if command == "migrate-worker":
        result = migrate(args)
    else:
        t, _ = load_topology(args.config)
        if command == "plan":
            result = t.describe(args.host)
        elif command == "use-host":
            host = local_host(t, args.name)
            folder = private_dir(config_dir())
            path = folder / "host-id"
            tmp = folder / (".host-id-" + str(os.getpid()))
            with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), "w") as f:
                f.write(host + "\n")
            os.replace(tmp, path)
            result = {"local_host": host}
        elif command == "render":
            host = local_host(t, args.host)
            source = args.source or t.hosts[host].source or Path.cwd()
            groups = render(t, host, args.output, source)
            result = {"host": host, "groups": [{"group": g.group, "required_keys": sorted(g.required_keys)} for g in groups]}
        else:
            c = Controller(t, args.host)
            if command == "apply":
                result = c.apply(source=args.source, install=args.install, adopt_existing=args.adopt_existing, announce=announce_deployment)
            elif command in ("start", "stop", "restart"):
                result = c.service_action(command, args.service, allow_disruption=getattr(args, "allow_disruption", False))
            elif command == "migration-plan":
                result = c.migration_plan(scan_compose=args.scan_compose)
            elif command == "retire-legacy":
                result = c.retire_legacy(container_ids=args.container, native_services=args.native, confirm=args.confirm)
            elif command == "logs":
                return c.logs(args.service)
            else:
                result = getattr(c, command)()
    print(json.dumps(result, indent=2))
    if command == "doctor" and (any(v == "unreachable" or v.startswith("HTTP 5") for v in result["endpoint_checks"].values())
            or any(t["status"] == "install_required" for t in result["local_intelligence_tools"].values())
            or (result.get("prometheus_scrapes") or {}).get("status") == "incomplete"):
        return 1
    return 0
