"""Read-only local legacy inventory and explicitly selected retirement.

Compose identity is the exact project/service label, never a container name
substring. Native retirement requires an existing Harness ownership marker.
Neither operation removes containers, volumes, models or credentials.
"""
import json
import re
import shutil

from .deployment_model import SERVICES, VOLUME_TARGETS
from .worker_services import NAMES, PREFIX


def _logical(group, name):
    return next((n for n, d in SERVICES.items()
                 if d.runtime == "compose" and d.group == group and d.container == name), None)


def containers(c):
    result = []
    for group in ("core", "research"):
        project = c.topology.deployment.project + ("-research" if group == "research" else "")
        rows = c.docker("container", "ls", "--all", "--no-trunc",
                        "--filter", "label=com.docker.compose.project=" + project,
                        "--format", '{{.ID}}\t{{.Names}}\t{{.Label "com.docker.compose.service"}}\t{{.State}}\t{{.Label "com.docker.compose.oneoff"}}')
        for line in rows.splitlines():
            fields = line.split("\t")
            if len(fields) != 5 or not re.fullmatch(r"[a-f0-9]{64}", fields[0]):
                raise RuntimeError("Unexpected Docker container inventory; refusing migration")
            ident, name, service, state, oneoff = fields
            result.append({"id": ident, "name": name, "group": group, "service": service,
                           "logical_service": _logical(group, service),
                           "state": state, "oneoff": oneoff.lower() == "true"})
    return result


def _external(c, logical):
    return (logical in c.topology.placement and c.topology.runtime(logical) == "external")


def _native_names(c):
    # Inspect known historical Harness units on the worker, including exporters
    # no longer selected. Never query a Compose-only NAS's systemd user bus.
    agent = c.topology.placement.get("agent")
    return NAMES if c.units or (agent and agent.host == c.host) else ()


def _volume_matches(c, row):
    logical = row["logical_service"]
    expected = c.topology.volume(logical)
    if not expected:
        return True
    mounts = json.loads(c.docker("container", "inspect", "--format", "{{json .Mounts}}", row["id"]))
    return any(m.get("Type") == "volume" and m.get("Name") == expected
               and m.get("Destination") == VOLUME_TARGETS[logical] for m in mounts)


def inventory(c, *, scan_compose=False):
    old = c.previous() or {}
    owned = set(old.get("names", ()))
    compose = (scan_compose or bool(old.get("groups")) or
               any(c.topology.runtime(n) == "compose" for n in c.names))
    rows = containers(c) if compose else []
    for row in rows:
        n = row["logical_service"]
        if _external(c, n):
            row["disposition"] = "external: untouched"
        elif n in owned and not row["oneoff"]:
            row["disposition"] = "applied"
        elif n in c.names and not row["oneoff"]:
            row["disposition"] = "adoption_candidate"
            row["volume_matches"] = _volume_matches(c, row)
        else:
            row["disposition"] = "unplaced: explicit retirement only"
    native = []
    names = _native_names(c)
    for info in c.native.status(names) if names else []:
        n = next(n for n, d in SERVICES.items() if d.runtime == "systemd" and
                 info["unit"] == PREFIX + d.container + ".service")
        disposition = ("external: untouched" if _external(c, n) else
                       "applied" if n in owned else
                       "unknown: manual intervention only" if info["active"] and not info["managed"] else
                       "adoption_candidate" if n in c.names and info["managed"] else
                       "legacy: explicit retirement only" if info["managed"] else "not_running")
        native.append({**info, "service": n, "disposition": disposition})
    # ss is optional. This is a local passive port observation, not ownership
    # evidence and never a reason to kill a PID.
    listeners = None
    if shutil.which("ss"):
        p = c.runner(["ss", "-H", "-ltn"], text=True, capture_output=True)
        if p.returncode == 0:
            listeners = []
            for line in p.stdout.splitlines():
                fields = line.split()
                if len(fields) >= 4:
                    address, _, port = fields[3].rpartition(":")
                    if port.isdecimal():
                        for n in c.names:
                            if (c.topology.runtime(n) == "systemd" or c.topology.published(n)) and c.topology.port(n) == int(port):
                                listeners.append({"service": n, "address": address, "port": int(port)})
    return {"host": c.host, "project": c.topology.deployment.project,
            "compose": rows, "native": native, "listeners": listeners,
            "note": "Listeners are not ownership evidence; unrecognized processes require manual shutdown."}


def require_adoption(c, old, approved, *, compose_rows=None):
    """Gate the first addition of existing services before recording ownership."""
    added = set(c.names) - set((old or {}).get("names", ()))
    compose = {n for n in added if c.topology.runtime(n) == "compose"}
    native = [SERVICES[n].container for n in c.names if n in added and c.topology.runtime(n) == "systemd"]
    candidates = []
    if compose:
        rows = containers(c) if compose_rows is None else compose_rows
        for n in sorted(compose):
            matches = [r for r in rows if r["logical_service"] == n and not r["oneoff"]]
            if len(matches) > 1:
                raise ValueError(f"Multiple existing containers for {n}; inspect migration-plan")
            if matches:
                if not _volume_matches(c, matches[0]):
                    raise ValueError(f"Existing {n} data mount does not match configured volume; inspect migration-plan")
                candidates.append(n)
    for s in c.native.status(native) if native else []:
        if s["active"] and not s["managed"]:
            raise ValueError(f"Unowned active unit {s['unit']}; stop it manually, never adopt it")
        if s["active"]:
            candidates.append(s["unit"])
    if candidates and not approved:
        raise ValueError("Existing services require explicit adoption: " + ", ".join(candidates) +
                         "; inspect harness deploy migration-plan, then apply --adopt-existing")


def retire(c, *, container_ids, native_services, confirm):
    if not confirm or not (container_ids or native_services):
        raise ValueError("Retirement requires explicit --container/--native targets and --confirm")
    old = c.previous() or {}
    owned = set(old.get("names", ()))
    rows = {r["id"]: r for r in containers(c)} if container_ids else {}
    selected = []
    for ident in dict.fromkeys(container_ids):
        r = rows.get(ident)
        if not r:
            raise ValueError("Select an exact container ID from this host's migration-plan")
        if r["logical_service"] in owned or _external(c, r["logical_service"]):
            raise ValueError("Applied or external services cannot be retired; use normal lifecycle commands for managed services")
        selected.append(r)
    units = []
    for n in dict.fromkeys(native_services):
        if n not in SERVICES or SERVICES[n].runtime != "systemd" or n in owned or _external(c, n):
            raise ValueError(f"Cannot retire {n}; select an unapplied, Harness-owned legacy native service")
        units.append(SERVICES[n].container)
    if units:
        for info in c.native.status(units):
            if not info["managed"]:
                raise ValueError(f"No Harness ownership marker for {info['unit']}; manual shutdown only")
    # All selected targets have been validated; no broad stop, kill, rm or -v.
    for r in selected:
        c.docker("container", "stop", "--time", "90", r["id"])
    if units:
        c.native.down(units)
    return {"host": c.host, "retired_containers": [r["id"] for r in selected],
            "retired_native": list(dict.fromkeys(native_services)), "volumes_preserved": True}
