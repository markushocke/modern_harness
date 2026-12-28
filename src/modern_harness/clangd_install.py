"""Install explicitly pinned official clangd Linux archive without sudo."""
from pathlib import Path, PurePosixPath
import hashlib
import json
import os
import platform
import shutil
import stat
import zipfile

from .tool_download import CLANGD_RELEASE, GH_HOSTS, MAX_BINARY, download
from .intelligence import sha256

MAX_EXPANDED = 1024 * 1024 * 1024


def tree_digest(root):
    root = Path(root)
    if root.is_symlink() or not root.is_dir():
        raise ValueError("Invalid managed clangd installation")
    h = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        if path.is_symlink() or not (path.is_dir() or path.is_file()):
            raise ValueError("Unexpected entry in managed clangd installation")
        if path.is_file():
            h.update(json.dumps([str(path.relative_to(root)), sha256(path)], separators=(",", ":")).encode())
    return h.hexdigest()


def extract_bundle(archive, target, version):
    """Reject traversals, links, special files, duplicates and excess expansion."""
    target = Path(target)
    prefix = "clangd_" + version
    target.mkdir(mode=0o700)
    try:
        with zipfile.ZipFile(archive) as z:
            seen, total = set(), 0
            infos = z.infolist()
            if len(infos) > 20000:
                raise ValueError("clangd archive contains too many entries")
            for item in infos:
                name = PurePosixPath(item.filename)
                mode = item.external_attr >> 16
                kind = stat.S_IFMT(mode)
                if (name.is_absolute() or not name.parts or name.parts[0] != prefix or
                        ".." in name.parts or "\\" in item.filename or ":" in item.filename or
                        name in seen or kind not in (0, stat.S_IFREG, stat.S_IFDIR)):
                    raise ValueError("Unsafe clangd archive entry")
                seen.add(name)
                total += item.file_size
                if total > MAX_EXPANDED:
                    raise ValueError("clangd archive too large")
                path = target.joinpath(*name.parts[1:])
                if item.is_dir():
                    path.mkdir(parents=True, exist_ok=True)
                else:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    with z.open(item) as source, path.open("xb") as dest:
                        shutil.copyfileobj(source, dest, length=65536)
                    path.chmod(0o700 if mode & 0o111 or path == target / "bin/clangd" else 0o600)
        exe = target / "bin/clangd"
        if not exe.is_file() or not (target / "lib/clang").is_dir():
            raise ValueError("Official clangd bundle lacks compiler executable/resource directory")
        return exe
    except BaseException:
        shutil.rmtree(target, ignore_errors=True)
        raise


def install(release, root, *, fetch=download):
    if platform.system() != "Linux" or platform.machine() not in ("x86_64", "amd64"):
        raise ValueError("Managed clangd archive installer supports Linux x86_64; configure host clangd on other architectures")
    root = Path(root)
    archive = root / "clangd.zip"
    url = f"{CLANGD_RELEASE}/{release.version}/clangd-linux-{release.version}.zip"
    fetch(url, archive, hosts=GH_HOSTS, limit=MAX_BINARY)
    if sha256(archive) != release.archive_sha256:
        raise ValueError("clangd archive digest mismatch")
    bundle = root / "clangd"
    exe = extract_bundle(archive, bundle, release.version)
    import subprocess
    home = root / ".clangd-check"
    home.mkdir(mode=0o700)
    result = subprocess.run([str(exe), "--version"], env={"PATH":"/usr/bin:/bin","HOME":str(home)},
                            cwd=root, capture_output=True, text=True, timeout=10, check=True)
    import re
    if not re.search(r"\bclangd version " + re.escape(release.version) + r"(?:\s|$)", result.stdout):
        raise ValueError("clangd executable version mismatch")
    shutil.rmtree(home)
    archive.unlink()
    return str(exe), str(bundle), tree_digest(bundle)
