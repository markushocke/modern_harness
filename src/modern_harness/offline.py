"""One host-side entry to credential-free, offline nono maintenance."""
import os
from pathlib import Path
import socket
import subprocess
import tempfile


def call(cfg, config_path, selection, spec, *, mode, max_output, graph_tools=()):
    from .worker_agent import validate_launch, sandbox_command, runtime_env
    from .worker_services import state_dir

    if selection.get().access != "write":
        raise ValueError("Offline maintenance requires a writable primary checkout")
    if mode not in ("verification", "graph"):
        raise ValueError("Unknown offline maintenance operation")
    validate_launch(cfg, config_path, selection, require_key=False)
    env = runtime_env(with_key=False)
    env["HARNESS_WORKSPACE"] = selection.encode()
    folder = state_dir()
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="offline-", dir=folder) as temp, \
         tempfile.TemporaryDirectory(prefix="mh-ipc-", dir="/tmp") as canary_dir, \
         socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as canary:
        config_dir = Path(temp)
        spec_file = config_dir / ("verification.json" if mode == "verification" else "graph-build.json")
        spec_file.write_text(spec.model_dump_json())
        spec_file.chmod(0o600)
        path = str(Path(canary_dir) / "host.sock")
        canary.bind(path)
        canary.listen(1)
        env["HARNESS_IPC_CANARY"] = path
        command = sandbox_command(cfg, selection, config_dir, canary_path=path,
                                  verification=mode == "verification", graph_build=mode == "graph",
                                  graph_tools=graph_tools)
        proc = subprocess.run(command, cwd=selection.cwd, env=env, stdout=subprocess.PIPE,
                              timeout=2 * spec.timeout_seconds + 120)
        if proc.returncode != 0:
            raise RuntimeError(f"Offline nono {mode} wrapper failed ({proc.returncode})")
        if len(proc.stdout) > max_output:
            raise RuntimeError("Unexpected offline wrapper output size")
        return proc.stdout
