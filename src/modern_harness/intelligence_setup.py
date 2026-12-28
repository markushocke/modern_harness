"""Explicit operator-side, versioned Serena installation. Never called by an agent."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

import tomlkit
import yaml

from .intelligence import sha256, validate_navigation
from .worker_config import SemanticNavigation, WorkerConfig
from .workspaces import Selection

DEFAULT_SERENA_VERSION = "2.1.0"


def outside(path, selection, cache):
    path = Path(path).expanduser().resolve()
    for other in (cache, *(c.root for c in selection.checkouts)):
        if path.is_relative_to(other) or other.is_relative_to(path):
            raise ValueError(f"Managed installation or config overlaps approved checkout/cache: {path}")
    return path


def dependency_digest(installation):
    """Fingerprint installed dependency files, not mutable bytecode or runtime cache."""
    root = Path(installation).resolve()
    sites = list(root.glob("lib/python*/site-packages"))
    if len(sites) != 1 or not sites[0].is_dir():
        raise ValueError("Expected one dedicated Python site-packages directory")
    site = sites[0]
    h = hashlib.sha256()
    for path in sorted(site.rglob("*")):
        if "__pycache__" in path.parts or path.suffix == ".pyc":
            continue
        if path.is_symlink():
            raise ValueError("Symlink in managed Serena dependency tree")
        if path.is_file():
            h.update(json.dumps([str(path.relative_to(site)), sha256(path)], separators=(",", ":")).encode())
    return h.hexdigest()


def run_host(argv, *, cwd):
    # Explicit setup only. Do not execute commands from repository configuration
    # or inherit model/research/SSH credentials into dependency subprocesses.
    names = ("PATH", "LANG", "LC_ALL", "SSL_CERT_FILE", "SSL_CERT_DIR")
    env = {name: os.environ[name] for name in names if name in os.environ}
    home = Path(cwd) / ".install-home"
    home.mkdir(mode=0o700, exist_ok=True)
    env.update(HOME=str(home), XDG_CONFIG_HOME=str(home / "config"), UV_CACHE_DIR=str(home / "cache"),
               PATH="/usr/local/bin:/usr/bin:/bin")
    subprocess.run(argv, cwd=cwd, env=env, check=True, timeout=1800)


def executable(path):
    resolved = shutil.which(os.path.expanduser(path))
    if not resolved:
        raise ValueError(f"Executable not found: {path}")
    return str(Path(resolved).resolve(strict=True))


def atomic_config(config_path, spec, original, *, section="semantic_navigation"):
    """Preserve comments; refuse concurrent config changes; 0600 replacement."""
    if config_path.read_bytes() != original:
        raise ValueError("worker.toml changed during setup; installation not enabled")
    doc = tomlkit.parse(original.decode("utf-8"))
    if "intelligence" not in doc:
        doc["intelligence"] = tomlkit.table()
    doc["intelligence"][section] = spec.model_dump(mode="json", exclude_none=True)
    data = tomlkit.dumps(doc)
    parsed = tomlkit.parse(data).unwrap()
    if "hosts" in parsed:
        from .deployment_model import Topology
        Topology.model_validate(parsed)
    else:
        WorkerConfig.model_validate(parsed)  # legacy migration fixture only
    fd, filename = tempfile.mkstemp(prefix=".worker-", dir=config_path.parent)
    try:
        with os.fdopen(fd, "w") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if config_path.read_bytes() != original:
            raise ValueError("worker.toml changed during setup; installation not enabled")
        os.replace(filename, config_path)
    finally:
        Path(filename).unlink(missing_ok=True)


def install_serena(tools_root, *, version=DEFAULT_SERENA_VERSION, clangd="clangd-18",
                   python="/usr/bin/python3", uv="uv", runner=run_host, clangd_root=None,
                   clangd_tree_sha256=None):
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        raise ValueError("Use an explicit Serena release x.y.z")
    clangd, python, uv = executable(clangd), executable(python), executable(uv)
    tools_root = Path(tools_root).expanduser().resolve()
    tools_root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if tools_root.stat().st_mode & 0o077:
        raise ValueError("Managed Serena tools directory must be private (0700)")
    # Unique directory, never overwrite a functioning installation. Python venv
    # entrypoint scripts embed their absolute path; do not rename the venv later.
    root = Path(tempfile.mkdtemp(prefix=version + "-", dir=tools_root))
    installation = root / "venv"
    try:
        requirements = root / "requirements.in"
        lock = root / "requirements.lock"
        requirements.write_text(f"serena-agent=={version}\n")
        runner([uv, "--no-config", "venv", "--no-managed-python", "--python", python, str(installation)], cwd=root)
        interpreter = str(installation / "bin/python")
        runner([uv, "--no-config", "pip", "compile", "--python", interpreter,
                "--generate-hashes", str(requirements), "-o", str(lock)], cwd=root)
        runner([uv, "--no-config", "pip", "sync", "--python", interpreter,
                "--require-hashes", "--strict", str(lock)], cwd=root)
        serena = installation / "bin/serena"
        # Ensure the installed release exposes the expected entrypoint without starting a project.
        runner([str(serena), "start-mcp-server", "--help"], cwd=root)
        templates = list(installation.glob("lib/python*/site-packages/serena/resources/serena_config.template.yml"))
        if len(templates) != 1:
            raise ValueError("Installed Serena release lacks the expected configuration template")
        data = yaml.safe_load(templates[0].read_text())
        if not isinstance(data, dict):
            raise ValueError("Invalid Serena configuration template")
        data["agent_interface"] = "tools"
        data["language_backend"] = "LSP"
        data["base_modes"] = []
        data["trusted_project_path_patterns"] = []
        data["web_dashboard"] = False
        data["web_dashboard_open_on_launch"] = False
        data["ls_specific_settings"] = {"cpp": {"ls_path": clangd}}
        config = root / "serena_config.yml"
        config.write_text(yaml.safe_dump(data, sort_keys=False))
        config.chmod(0o600)
        spec = SemanticNavigation(installation=str(installation), executable=str(serena),
                                  executable_sha256=sha256(serena), clangd=clangd,
                                  clangd_sha256=sha256(clangd), version=version, config=str(config),
                                  dependency_sha256=dependency_digest(installation),
                                  clangd_root=clangd_root, clangd_tree_sha256=clangd_tree_sha256)
        (root / "manifest.json").write_text(json.dumps({
            "navigation": spec.model_dump(mode="json"), "lock_sha256": sha256(lock),
            "python": python, "python_sha256": sha256(python)
        }, indent=2))
        shutil.rmtree(root / ".install-home", ignore_errors=True)
        return spec, root, lock
    except BaseException:
        shutil.rmtree(root, ignore_errors=True)
        raise


def prepare_navigation_project(spec, selection):
    """Explicit declarative opt-in, create-only, never run CMake or change settings."""
    if spec is None or not spec.prepare_project:
        return
    project = selection.cwd / ".serena/project.yml"
    if project.exists():
        return
    if (selection.get().access != "write" or project.parent.is_symlink() or project.is_symlink()
            or not project.parent.resolve().is_relative_to(selection.cwd)):
        raise ValueError("Cannot create Serena project configuration outside a writable checkout")
    from .intelligence import validate_compilation_database
    validate_compilation_database(selection)
    project.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix=".project-", dir=project.parent)
    try:
        with os.fdopen(fd, "w") as stream:
            yaml.safe_dump({"project_name": selection.primary, "language_servers": ["cpp"], "read_only": True}, stream)
        # Commit with create-only semantics; an existing project config wins.
        try:
            os.link(temp, project, follow_symlinks=False)
        except FileExistsError:
            pass
    finally:
        Path(temp).unlink(missing_ok=True)


def setup(config_path, selection: Selection, cache, *, version=DEFAULT_SERENA_VERSION,
          clangd="clangd-18", python="/usr/bin/python3", enable=True, prepare_project=False,
          tools_root=None, runner=run_host):
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        raise ValueError("Use an explicit Serena release x.y.z")
    config_path = outside(config_path, selection, cache)
    original = config_path.read_bytes()
    clangd = executable(clangd)
    python = executable(python)
    uv = executable("uv")
    for path in (clangd, python, uv):
        outside(path, selection, cache)
    tools_root = outside(tools_root or Path.home() / ".local/share/modern-harness/tools/serena", selection, cache)
    tools_root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if tools_root.stat().st_mode & 0o077:
        raise ValueError("Managed Serena tools directory must be private (0700)")
    project = selection.cwd / ".serena/project.yml"
    if enable:
        if not (selection.cwd / "compile_commands.json").is_file():
            raise ValueError("Generate the real compile_commands.json first; setup does not run CMake")
        if not project.exists() and not prepare_project:
            raise ValueError("Prepare .serena/project.yml or pass --prepare-project")
        if prepare_project and not project.exists():
            if selection.get().access != "write" or not project.parent.resolve().is_relative_to(selection.cwd):
                raise ValueError("Cannot create Serena project configuration outside a writable checkout")
    spec, root, lock = install_serena(tools_root, version=version, clangd=clangd,
                                      python=python, runner=runner)
    try:
        if enable:
            # Create only the explicitly requested project file, never overwrite local settings.
            if not project.exists():
                project.parent.mkdir(parents=True, exist_ok=True)
                with project.open("x") as stream:
                    yaml.safe_dump({"project_name": selection.primary, "language_servers": ["cpp"], "read_only": True}, stream)
            validate_navigation(spec, selection, cache)
            atomic_config(config_path, spec, original)
        return {"installation": str(root), "version": version, "enabled": enable,
                "lock": str(lock), "navigation": spec.model_dump(mode="json"),
                "next": "Run harness agent --check and verify real definitions/references in nono"}
    except BaseException:
        # Keep the existing working configuration intact. A newly created project
        # file is explicit operator work and remains for inspection/retry.
        shutil.rmtree(root, ignore_errors=True)
        raise
