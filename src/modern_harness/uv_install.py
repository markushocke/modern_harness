"""Pinned uv bootstrap from its official platform wheel; no remote script/pip install."""
import json
from pathlib import Path
import platform
import re
import shutil
import zipfile

from .intelligence import sha256
from .tool_download import download

PYPI_HOSTS = ("pypi.org", "files.pythonhosted.org")


def install(version, root, *, fetch=download):
    if platform.system() != "Linux":
        raise ValueError("Managed uv bootstrap supports Linux")
    arch = {"x86_64":"x86_64", "amd64":"x86_64", "aarch64":"aarch64", "arm64":"aarch64"}.get(platform.machine())
    if not arch:
        raise ValueError("No supported Linux uv wheel for this architecture")
    root = Path(root)
    meta = root / "uv-release.json"
    fetch(f"https://pypi.org/pypi/uv/{version}/json", meta, hosts=PYPI_HOSTS, limit=2*1024*1024)
    data = json.loads(meta.read_text())
    if not isinstance(data, dict) or data.get("info", {}).get("name") != "uv" or data.get("info", {}).get("version") != version:
        raise ValueError("uv metadata version mismatch")
    pattern = re.compile(r"uv-" + re.escape(version) + r"-py3-none-manylinux[^/]*_" + arch + r"(?:\.manylinux[^/]*_" + arch + r")?\.whl")
    matches = [item for item in data.get("urls", []) if not item.get("yanked") and pattern.fullmatch(item.get("filename", ""))]
    if len(matches) != 1:
        raise ValueError("Expected one compatible pinned uv wheel")
    asset = matches[0]
    digest = asset.get("digests", {}).get("sha256", "")
    if not re.fullmatch(r"[a-f0-9]{64}", digest):
        raise ValueError("Missing uv wheel digest")
    wheel = root / asset["filename"]
    fetch(asset.get("url", ""), wheel, hosts=PYPI_HOSTS, limit=128*1024*1024)
    if sha256(wheel) != digest:
        raise ValueError("uv wheel digest mismatch")
    # uv wheel publishes a native executable at this exact path; no wheel
    # installation, arbitrary archive extraction or package hooks required.
    member = f"uv-{version}.data/scripts/uv"
    tool = root / "uv"
    with zipfile.ZipFile(wheel) as z:
        matches = [i for i in z.infolist() if i.filename == member]
        if len(matches) != 1 or not 1 <= matches[0].file_size <= 256*1024*1024:
            raise ValueError("uv wheel does not contain one bounded executable")
        with z.open(matches[0]) as source, tool.open("xb") as dest:
            shutil.copyfileobj(source, dest, length=65536)
    tool.chmod(0o700)
    # The pinned wheel must actually expose the requested executable version.
    import subprocess
    home = root / ".uv-check"
    home.mkdir(mode=0o700)
    result = subprocess.run([str(tool), "--version"], env={"PATH":"/usr/bin:/bin", "HOME":str(home)},
                            cwd=root, capture_output=True, text=True, timeout=10, check=True)
    if not result.stdout.startswith("uv " + version + " ") and result.stdout.strip() != "uv " + version:
        raise ValueError("uv executable version mismatch")
    wheel.unlink()
    shutil.rmtree(home)
    return str(tool)
