"""Explicit verified local artifact installation; no curl|sh or agent hooks."""
import json
import os
from pathlib import Path
import tempfile
import shutil
import re
from io import BytesIO

from filelock import FileLock

from .session_memory import SessionMemorySpec, SessionMemoryConfig, validate, digest, environment
from .verification import execute


def warm_models(spec, *, download_models, run=execute):
    """Only synthetic inputs. Exercise actual indexing plus recall in a fresh store."""
    with tempfile.TemporaryDirectory(prefix="funes-install-") as temp:
        path = Path(temp)
        (path / "home").mkdir()
        (path / "funes").mkdir()
        data = SessionMemoryConfig(spec=spec, root=temp, workspace="installation")
        env = environment(data)
        if download_models:
            env.pop("HF_HUB_OFFLINE")
        def command(args, timeout=600):
            output = BytesIO()
            result = run([spec.executable, *args], path, timeout, max_output=64000, output=output, env=env)
            if result["exit_code"] != 0 or not result["complete_output"]:
                raise ValueError("Funes explicit installation/prewarm failed; no declaration activated")
            return output.getvalue().decode(errors="replace")
        if not re.search(r"(?<![\d.])" + re.escape(spec.version) + r"(?![\d.])", command(["--version"], 10)):
            raise ValueError("Funes release version mismatch")
        if download_models:
            fixture = path / "warm.funes.jsonl"
            fixture.write_text("".join(json.dumps({"format": 1, "session_id": "warm", "turn_uuid": str(i),
                "seq": i, "ts": "2026-01-01T00:00:00Z", "role": "user", "harness": "harness-warm",
                "blocks": [{"block_type": "text", "text": text}]}) + "\n" for i, text in enumerate(
                    ("Cooperative cancellation checks.", "Testing cancellation timing.", "Versioned contracts."))))
            command(["index", "--check", str(fixture)])
            command(["index", str(fixture)])
            # Recall can initialize the reranker separately from the indexer.
            command(["recall", "--memory", "local", "--k", "1", "--", "cancellation"])
            # Repeat in a fresh store, so the offline smoke exercises both
            # model paths instead of relying on the first index.
            offline = path / "offline-funes"
            offline.mkdir()
            env.update(HF_HUB_OFFLINE="1", FUNES_HOME=str(offline))
            command(["index", str(fixture)])
            command(["recall", "--memory", "local", "--k", "1", "--", "cancellation"])


def install_artifact(root, *, binary, sha256, version, model_cache=None, download_models=False, run=execute):
    """Install verified release bytes and prepare the dedicated model cache."""
    root = Path(root).expanduser().resolve()
    source = Path(binary).expanduser().resolve(strict=True)
    spec = SessionMemorySpec(allow_local_transcripts=True, executable=str(root / version / "funes"),
                            executable_sha256=sha256, version=version,
                            model_cache=str(Path(model_cache or root / version / "models").expanduser().resolve()))
    if not source.is_file() or digest(source) != sha256:
        raise ValueError("Funes artifact does not match the pinned checksum")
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
        if (models / "token").exists():
            raise ValueError("Use a model-only cache without credentials")
        warm_models(spec, download_models=download_models, run=run)
    return spec


def setup(config_path, selection, cache, *, binary, sha256, version, model_cache=None,
          download_models=False, tools_root=None, enable=True):
    from .intelligence_setup import atomic_config, outside
    from .worker_services import state_dir
    root = outside(tools_root or (Path.home() / ".local/share/modern-harness/tools/funes"), selection, cache)
    models = outside(model_cache or root / version / "models", selection, cache)
    for path in (root, models):
        if path.is_relative_to(state_dir()) or state_dir().is_relative_to(path):
            raise ValueError("Installation/cache overlaps private worker state")
    config_path = outside(config_path, selection, cache)
    original = config_path.read_bytes()
    spec = install_artifact(root, binary=binary, sha256=sha256, version=version,
                            model_cache=models, download_models=download_models)
    validate(spec, selection, cache)
    if enable:
        atomic_config(config_path, spec, original, section="session_memory")
    return {"installed": spec.executable, "version": version, "configured": enable}
