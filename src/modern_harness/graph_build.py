"""Pinned compiler-produced graph generation in a separate offline nono run."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile

from .code_graph import Graph, MAX_INDEX, import_graph, snapshot
from .lifecycle_config import GraphBuildSpec
from .intelligence import sha256
from .verification import execute, succeeded


def checked_tools(spec, selection, cache=None):
    roots = [c.root for c in selection.checkouts]
    if cache is not None:
        roots.append(Path(cache).resolve())
    paths = []
    for path, digest in ((spec.producer, spec.producer_sha256), (spec.converter, spec.converter_sha256)):
        path = Path(path).resolve(strict=True)
        if any(path.is_relative_to(r) for r in roots):
            raise ValueError("Graph tools must be installed outside approved checkouts/cache")
        if not path.is_file() or not os.access(path, os.X_OK) or sha256(path) != digest:
            raise ValueError("Graph executable missing or hash mismatch")
        paths.append(str(path))
    return paths


def ensure_graph(cfg, config_path, selection, spec):
    from .worker_agent import managed_cache
    from .offline import call
    from .project_runtime import state_dir

    cache = managed_cache()
    tools = checked_tools(spec, selection, cache)
    build_pin = hashlib.sha256(spec.model_dump_json().encode()).hexdigest()
    before = snapshot(selection, cache=cache)
    if not before["compilation_database"]:
        raise ValueError("Generate root compile_commands.json before graph generation")
    current = Graph(selection, cache).status()
    if current["status"] == "current" and current.get("build_pin") == build_pin:
        return {"action": "unchanged", "documents": current["documents"], "occurrences": current["occurrences"]}
    blob = call(cfg, config_path, selection, spec, mode="graph", max_output=MAX_INDEX, graph_tools=tools)
    checked_tools(spec, selection, cache)
    state = state_dir()
    with tempfile.TemporaryDirectory(prefix="graph-import-", dir=state) as folder:
        folder = Path(folder)
        index = folder / "index.json"
        index.write_bytes(blob)
        manifest = folder / "snapshot.json"
        manifest.write_text(json.dumps(before))
        result = import_graph(selection, index, manifest, cache=cache, build_pin=build_pin)
    return {"action": "rebuilt", "documents": result["documents"], "occurrences": result["occurrences"]}


def build_inside(spec, selection, output):
    tools = checked_tools(spec, selection)
    # Unique output path inside the expressly writable checkout. Never read or
    # overwrite an existing index.scip. No network or untrusted command discovery.
    with tempfile.TemporaryDirectory(prefix=".harness-scip-", dir=selection.cwd) as folder:
        folder = Path(folder)
        index = folder / "index.scip"
        argv = [tools[0], *(arg.replace("{index}", str(index)) for arg in spec.producer_args)]
        result = execute(argv, selection.cwd, spec.timeout_seconds, show_output=True,telemetry_component="graph_build")
        if not succeeded(result):
            raise RuntimeError("SCIP producer failed")
        if index.is_symlink() or not index.is_file() or not 0 < index.stat().st_size <= MAX_INDEX:
            raise ValueError("Missing or oversized SCIP artifact")
        with tempfile.TemporaryFile(dir=folder) as converted:
            result = execute([tools[1], "print", "--json", str(index)], selection.cwd, spec.timeout_seconds,
                             max_output=MAX_INDEX, output=converted,telemetry_component="graph_build")
            if not succeeded(result) or not result["output_bytes"]:
                raise RuntimeError("SCIP conversion failed")
            checked_tools(spec, selection)
            converted.seek(0)
            shutil.copyfileobj(converted, output)


def run_inside(spec_file):
    from .worker_agent import check_ipc
    from .workspaces import decode
    check_ipc()
    spec_file = Path(spec_file)
    if spec_file.stat().st_size > 64_000:
        raise ValueError("Graph producer spec exceeds size limit")
    spec = GraphBuildSpec.model_validate_json(spec_file.read_bytes())
    selection = decode(os.getenv("HARNESS_WORKSPACE"), Path.cwd())
    build_inside(spec, selection, sys.stdout.buffer)
