"""Reconcile optional agent tooling on its owner host only.

One canonical desired topology, private per-host receipt, runtime path/digest
contracts. Installation is explicitly invoked by deploy apply --install.
"""
import json
import os
from pathlib import Path
import platform
import shutil
import tempfile

from .tool_contracts import FunesDeclaration, SerenaDeclaration
from .session_memory import SessionMemorySpec, digest
from .worker_config import SemanticNavigation
from .tool_download import FUNES_RELEASE, HF_HOSTS, MAX_BINARY, manifest_digest, download

TYPES = {"session_memory": (FunesDeclaration, SessionMemorySpec),
         "semantic_navigation": (SerenaDeclaration, SemanticNavigation)}


def desired(topology):
    return {name: getattr(topology.intelligence, name) for name in TYPES}


def declarations(topology):
    owner = topology.placement.get("agent")
    return [{"tool": name, "host": owner.host, "version": spec.version,
             "managed": isinstance(spec, TYPES[name][0])}
            for name, spec in desired(topology).items()
            if owner and spec is not None and not (isinstance(spec, TYPES[name][0]) and not spec.enabled)]


def deploy_path(topology, host):
    state = Path(os.getenv("XDG_STATE_HOME", str(Path.home() / ".local/state")))
    return state / "modern-harness/deploy" / topology.deployment.project / host


def tools_path(topology, host):
    data = Path(os.getenv("XDG_DATA_HOME", str(Path.home() / ".local/share")))
    return (data / "modern-harness/tools/deploy" / topology.deployment.project / host).resolve()


def install_funes(declaration, root, *, fetch=download, artifact=None):
    if platform.system() != "Linux":
        raise ValueError("Managed Funes installation supports Linux")
    assets = {"x86_64": "funes-x86_64-linux", "amd64": "funes-x86_64-linux",
              "aarch64": "funes-aarch64-linux", "arm64": "funes-aarch64-linux"}
    asset = assets.get(platform.machine())
    if not asset:
        raise ValueError("No managed Funes release for this machine architecture")
    release = f"{FUNES_RELEASE}/v{declaration.version}"
    version, sums, binary = (root / name for name in ("VERSION", "SHA256SUMS", asset))
    fetch(release + "/VERSION", version, hosts=HF_HOSTS, limit=1024)
    if version.read_text().strip().removeprefix("v") != declaration.version:
        raise ValueError("Funes tagged release version mismatch")
    fetch(release + "/SHA256SUMS", sums, hosts=HF_HOSTS, limit=64000)
    checksum = manifest_digest(sums.read_text(), asset)
    if declaration.sha256 and declaration.sha256 != checksum:
        raise ValueError("Funes upstream checksum differs from the independent pinned checksum")
    fetch(release + "/" + asset, binary, hosts=HF_HOSTS, limit=MAX_BINARY)
    if digest(binary) != checksum:
        raise ValueError("Funes release binary digest mismatch")
    if artifact is None:
        from .session_memory_setup import install_artifact
        artifact = install_artifact
    spec = artifact(root, binary=binary, sha256=checksum, version=declaration.version, download_models=True)
    binary.unlink()
    return spec


def install_navigation(declaration, root):
    from .intelligence_setup import install_serena, executable
    from .uv_install import install as install_uv
    # Python already exists on every Harness host; do not install a second
    # system runtime or run a package manager with elevated privileges.
    python = executable(declaration.python)
    if declaration.clangd_release:
        from .clangd_install import install
        clangd, bundle, tree = install(declaration.clangd_release, root)
    else:
        clangd, bundle, tree = executable(declaration.clangd), None, None
    uv = install_uv(declaration.uv_version, root)
    spec, _, _ = install_serena(root / "serena", version=declaration.version, clangd=clangd,
                                 python=python, uv=uv, clangd_root=bundle, clangd_tree_sha256=tree)
    return spec.model_copy(update={"prepare_project": declaration.prepare_project})


def model_cache_digest(root):
    """Fingerprint a dedicated prewarmed cache, including in-tree hub symlinks."""
    import hashlib
    root = Path(root)
    h = hashlib.sha256()
    count, total = 0, 0
    for path in sorted(root.rglob("*")):
        relative = str(path.relative_to(root))
        count += 1
        if count > 10000:
            raise ValueError("Funes model cache entry budget exceeded")
        if path.is_symlink():
            resolved = path.resolve(strict=True)
            if not resolved.is_relative_to(root) or not resolved.is_file():
                raise ValueError("Funes model cache link leaves the dedicated cache")
            row = [relative, "link", str(resolved.relative_to(root))]
        elif path.is_file():
            total += path.stat().st_size
            if total > 16 * 1024**3:
                raise ValueError("Funes model cache byte budget exceeded")
            row = [relative, "file", digest(path)]
        elif path.is_dir():
            row = [relative, "dir"]
        else:
            raise ValueError("Unsupported Funes model cache entry")
        h.update(json.dumps(row, separators=(",", ":")).encode())
    if not total:
        raise ValueError("Funes model cache has no model content")
    return h.hexdigest()


class ManagedTools:
    def __init__(self, topology, host, *, state=None, root=None, installers=None):
        self.topology, self.host = topology, host
        self.owner = bool(topology.placement.get("agent") and topology.placement["agent"].host == host)
        self.state = Path(state or deploy_path(topology, host))
        self.root = Path(root or tools_path(topology, host)).resolve()
        self.installer = installers or {"session_memory": install_funes, "semantic_navigation": install_navigation}

    @property
    def receipt(self):
        return self.state / "tools.json"

    def read(self):
        if not self.receipt.exists():
            return {}
        st = self.receipt.lstat()
        if (self.receipt.is_symlink() or not self.receipt.is_file() or st.st_uid != os.getuid()
                or st.st_mode & 0o077 or st.st_size > 256000):
            raise ValueError("Invalid private managed tool manifest")
        value = json.loads(self.receipt.read_text())
        if not isinstance(value, dict) or set(value) - set(TYPES):
            raise ValueError("Invalid managed tool manifest")
        return value

    def managed(self):
        if not self.owner:
            return {}
        return {name: spec for name, spec in desired(self.topology).items()
                if isinstance(spec, TYPES[name][0]) and spec.enabled}

    def check(self, name, declaration, record):
        if not isinstance(record, dict) or record.get("desired") != declaration.model_dump(mode="json"):
            raise ValueError("Missing or changed tool declaration")
        spec = TYPES[name][1].model_validate(record.get("runtime"))
        if spec.version != declaration.version:
            raise ValueError("Installed tool version mismatch")
        if name == "session_memory":
            exe, models = Path(spec.executable), Path(spec.model_cache)
            for path in (exe, models):
                if not path.is_relative_to(self.root) or path.resolve(strict=True) != path:
                    raise ValueError("Funes receipt path outside managed installation")
            if (not exe.is_file() or not os.access(exe, os.X_OK) or digest(exe) != spec.executable_sha256
                    or declaration.sha256 and declaration.sha256 != spec.executable_sha256):
                raise ValueError("Funes pinned executable digest mismatch")
            if not models.is_dir() or not any(models.iterdir()) or (models / "token").exists():
                raise ValueError("Funes prewarmed model cache missing or invalid")
            if model_cache_digest(models) != record.get("model_cache_sha256"):
                raise ValueError("Funes prewarmed model cache digest mismatch")
        else:
            from .intelligence_setup import dependency_digest
            from .intelligence import sha256
            root, config, exe, clangd = map(Path, (spec.installation, spec.config, spec.executable, spec.clangd))
            for path in (root, config, exe):
                if not path.is_relative_to(self.root) or path.resolve(strict=True) != path:
                    raise ValueError("Serena receipt path outside managed installation")
            if (not root.is_dir() or not (root / "pyvenv.cfg").is_file() or not exe.is_file()
                    or not os.access(exe, os.X_OK) or sha256(exe) != spec.executable_sha256
                    or not clangd.is_file() or not os.access(clangd, os.X_OK)
                    or sha256(clangd) != spec.clangd_sha256
                    or sha256(config) != record.get("config_sha256")
                    or sha256(root / "bin/python") != record.get("python_sha256")
                    or not spec.dependency_sha256 or dependency_digest(root) != spec.dependency_sha256):
                raise ValueError("Serena/clangd pinned installation digest mismatch")
            if declaration.clangd_release:
                from .clangd_install import tree_digest
                if not spec.clangd_root or not Path(spec.clangd_root).is_relative_to(self.root):
                    raise ValueError("Missing managed clangd resource root")
                if tree_digest(spec.clangd_root) != spec.clangd_tree_sha256:
                    raise ValueError("Clangd resource digest mismatch")
            elif spec.clangd_root:
                raise ValueError("Unexpected managed clangd archive")
        return spec

    def resolve(self, *, skip=()):
        """No install, process launch, network, or project write."""
        result = {name: None for name in TYPES}
        if not self.owner:
            return result
        entries = self.read() if self.managed() else {}
        for name, spec in desired(self.topology).items():
            if name in skip or spec is None:
                continue
            if isinstance(spec, TYPES[name][0]):
                if not spec.enabled:
                    continue
                try:
                    result[name] = self.check(name, spec, entries.get(name))
                except (ValueError, OSError) as exc:
                    raise ValueError(f"{name} not ready ({exc}); run harness deploy apply --install on the agent host") from None
            else:
                result[name] = spec
        return result

    def status(self):
        if not self.owner:
            return {}
        result = {}
        entries = self.read() if self.managed() else {}
        for name, declaration in desired(self.topology).items():
            if declaration is None:
                continue
            if not isinstance(declaration, TYPES[name][0]):
                result[name] = {"status": "external", "version": declaration.version}
            elif not declaration.enabled:
                result[name] = {"status": "disabled", "version": declaration.version}
            else:
                try:
                    self.check(name, declaration, entries.get(name))
                    status = "ready"
                except (ValueError, OSError):
                    status = "install_required"
                result[name] = {"status": status, "version": declaration.version}
        return result

    def apply(self, *, install):
        """Install/reuse all declared tools, atomically activate only a complete set."""
        if not self.managed():
            return self.status()
        if not install:
            self.resolve()
            return self.status()
        from .deployment_runtime import private_dir, write_json
        from .worker_agent import managed_cache
        from .worker_services import state_dir
        # The installation root is not part of any configured workspace,
        # project/cache/state directory, or privileged deployment state.
        roots = [managed_cache(), state_dir().resolve(), self.state.resolve()]
        roots += [Path(w.root).expanduser().resolve() for w in self.topology.workspaces.values()]
        if any(self.root.is_relative_to(other) or other.is_relative_to(self.root) for other in roots):
            raise ValueError("Managed installation root overlaps checkout/cache/private state")
        private_dir(self.root)
        private_dir(self.state)
        entries = self.read()
        changed, created = False, []
        try:
            for name, spec in self.managed().items():
                try:
                    self.check(name, spec, entries.get(name))
                    continue
                except (ValueError, OSError):
                    pass
                # A new generation is never in the agent's read grants until
                # the completed receipt is committed. Old installations and
                # all session state are preserved on upgrade/failure.
                if name == "semantic_navigation":
                    from .intelligence_setup import executable
                    paths = [executable(spec.python)]
                    if spec.clangd_release is None:
                        paths.append(executable(spec.clangd))
                    # An operator may run deploy from a trusted Harness checkout,
                    # but must not accidentally pick executables from any checkout.
                    import subprocess
                    git = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True)
                    excluded = roots + ([Path(git.stdout.strip()).resolve()] if git.returncode == 0 else [])
                    if any(Path(path).resolve().is_relative_to(other) for other in excluded for path in paths):
                        raise ValueError("Configured host tool is inside a checkout/cache/private state")
                root = Path(tempfile.mkdtemp(prefix=name+"-"+spec.version+"-", dir=self.root))
                created.append(root)
                runtime = self.installer[name](spec, root)
                record = {"desired": spec.model_dump(mode="json"), "runtime": runtime.model_dump(mode="json")}
                if name == "semantic_navigation":
                    from .intelligence import sha256
                    record["config_sha256"] = sha256(runtime.config)
                    record["python_sha256"] = sha256(Path(runtime.installation) / "bin/python")
                else:
                    record["model_cache_sha256"] = model_cache_digest(runtime.model_cache)
                self.check(name, spec, record)
                entries[name] = record
                changed = True
            if changed:
                write_json(self.receipt, entries)
        except BaseException:
            for root in created:
                shutil.rmtree(root, ignore_errors=True)
            raise
        return self.status()
