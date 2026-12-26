"""Explicit verified local artifact installation; no curl|sh or agent hooks."""
import json
import os
from pathlib import Path
import tempfile
import shutil

from filelock import FileLock

from .session_memory import SessionMemorySpec, SessionMemoryConfig, validate, digest, environment
from .verification import execute


def setup(config_path, selection, cache, *, binary, sha256, version, model_cache=None,
          download_models=False, tools_root=None, enable=True):
    from .intelligence_setup import atomic_config, outside
    root = Path(tools_root or (Path.home() / ".local/share/modern-harness/tools/funes")).expanduser().resolve()
    outside(root, selection, cache)
    source = Path(binary).expanduser().resolve(strict=True)
    spec = SessionMemorySpec(allow_local_transcripts=True, executable=str(root / version / "funes"),
                            executable_sha256=sha256, version=version,
                            model_cache=str(Path(model_cache or root / version / "models").expanduser().resolve()))
    if not source.is_file() or digest(source) != sha256:
        raise ValueError("Funes artifact does not match the operator-pinned checksum")
    from .worker_services import state_dir
    models = outside(spec.model_cache, selection, cache)
    for path in (root, models):
        if path.is_relative_to(state_dir()) or state_dir().is_relative_to(path):
            raise ValueError("Installation/cache overlaps private worker state")
    original = config_path.read_bytes()
    target = Path(spec.executable)
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with FileLock(str(target.parent / "install.lock"), timeout=30):
        if target.exists():
            if target.is_symlink() or digest(target) != sha256:
                raise ValueError("Existing pinned version differs; do not overwrite")
        else:
            fd, temp = tempfile.mkstemp(prefix=".funes-", dir=target.parent)
            os.close(fd)
            try:
                shutil.copyfile(source, temp)
                if digest(Path(temp)) != sha256:
                    raise ValueError("Artifact changed during copy")
                os.chmod(temp, 0o700)
                os.replace(temp, target)
            finally:
                Path(temp).unlink(missing_ok=True)
        models = Path(spec.model_cache)
        models.mkdir(mode=0o700, parents=True, exist_ok=True)
        validate(spec, selection, cache)
        # Explicit operator-only download with synthetic content, isolated home
        # and no credentials. Runtime remains offline even if prewarming fails.
        with tempfile.TemporaryDirectory(prefix="funes-install-") as temp:
            path = Path(temp)
            (path / "home").mkdir()
            (path / "funes").mkdir()
            data = SessionMemoryConfig(spec=spec, root=temp, workspace=selection.encode())
            env = environment(data)
            if download_models:
                env.pop("HF_HUB_OFFLINE")
            from io import BytesIO
            def command(args, timeout=600):
                output = BytesIO()
                result = execute([str(target), *args], path, timeout, max_output=64000, output=output, env=env)
                if result["exit_code"] != 0 or not result["complete_output"]:
                    raise ValueError("Funes explicit installation/prewarm failed; configuration unchanged")
                return output.getvalue().decode(errors="replace")
            import re
            if not re.search(r"(?<![\d.])" + re.escape(version) + r"(?![\d.])", command(["--version"], 10)):
                raise ValueError("Funes release version mismatch")
            if download_models:
                fixture = path / "warm.funes.jsonl"
                fixture.write_text("".join(json.dumps({"format": 1, "session_id": "warm", "turn_uuid": str(i),
                    "seq": i, "ts": "2026-01-01T00:00:00Z", "role": "user", "harness": "harness-warm",
                    "blocks": [{"block_type": "text", "text": text}]}) + "\n" for i, text in enumerate(
                        ("Cooperative cancellation checks.", "Testing cancellation timing.", "Versioned contracts."))))
                command(["index", "--check", str(fixture)])
                command(["index", str(fixture)])
                command(["recall", "--memory", "local", "--k", "1", "--", "cancellation"])
            if enable:
                atomic_config(config_path, spec, original, section="session_memory")
    return {"installed": str(target), "version": version, "configured": enable}
