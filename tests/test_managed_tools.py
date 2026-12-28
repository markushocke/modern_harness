"""Deployment tool installation/failure boundaries; no real release download in CI."""
import json
from pathlib import Path
import stat
from types import SimpleNamespace
import zipfile

import httpx
import pytest

from modern_harness.deployment_model import Topology, load_topology
from modern_harness.deployment_runtime import Controller
from modern_harness.managed_tools import ManagedTools, install_funes
from modern_harness.session_memory import SessionMemorySpec, digest
from modern_harness.tool_contracts import FunesDeclaration
from modern_harness.tool_download import download, HF_HOSTS, manifest_digest
from modern_harness.clangd_install import extract_bundle, tree_digest
from modern_harness.worker_config import SemanticNavigation

ROOT = Path(__file__).parents[1]


def topology(*, funes=True, serena=False):
    data = load_topology(ROOT / "deployments/harness.example.toml")[0].model_dump(mode="json")
    if funes:
        data["intelligence"]["session_memory"] = {"enabled": True, "version": "1.14.0"}
    if serena:
        data["intelligence"]["semantic_navigation"] = {"enabled": True, "version": "2.1.0"}
    return Topology.model_validate(data)


def funes_fixture(spec, root):
    root.mkdir(exist_ok=True)
    exe = root / "funes"
    exe.write_text("test artifact: " + spec.version)
    exe.chmod(0o700)
    models = root / "models"
    models.mkdir()
    (models / "synthetic-model").write_text("prewarmed fixture")
    return SessionMemorySpec(allow_local_transcripts=True, executable=str(exe),
        executable_sha256=digest(exe), version=spec.version, model_cache=str(models))


def serena_fixture(spec, root):
    from modern_harness.intelligence_setup import dependency_digest
    venv = root / "venv"
    (venv / "bin").mkdir(parents=True)
    (venv / "lib/python3.12/site-packages").mkdir(parents=True)
    (venv / "pyvenv.cfg").touch()
    (venv / "lib/python3.12/site-packages/dependency.py").write_text("fixture")
    exe = venv / "bin/serena"
    clangd = root / "clangd"
    for path in (exe, clangd, venv / "bin/python"):
        path.write_text("synthetic tool")
        path.chmod(0o700)
    config = root / "config.yml"
    config.write_text("web_dashboard: false")
    return SemanticNavigation(installation=str(venv), executable=str(exe),
        executable_sha256=digest(exe), clangd=str(clangd), clangd_sha256=digest(clangd),
        config=str(config), version=spec.version, dependency_sha256=dependency_digest(venv))


def test_declarative_projection_is_host_owned_atomic_and_idempotent(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    t = topology(serena=True)
    monkeypatch.setattr("modern_harness.intelligence_setup.executable", lambda _: "/usr/bin/python3")
    assert t.describe("storage")["intelligence_tools"] == []
    assert {x["tool"] for x in t.describe("compute")["intelligence_tools"]} == {"session_memory", "semantic_navigation"}
    assert t.worker_config("storage").intelligence.session_memory is None
    assert t.worker_config("compute", resolve_tools=False).intelligence.session_memory is None
    with pytest.raises(ValueError, match="deploy apply --install"):
        t.worker_config("compute")
    calls = []
    def install_f(spec, root):
        calls.append(("funes", spec.version))
        return funes_fixture(spec, root)
    def install_s(spec, root):
        calls.append(("serena", spec.version))
        return serena_fixture(spec, root)
    installers = {"session_memory": install_f, "semantic_navigation": install_s}
    tools = ManagedTools(t, "compute", installers=installers)
    assert ManagedTools(t, "storage", installers=installers).apply(install=True) == {}
    assert calls == []
    assert tools.status()["session_memory"]["status"] == "install_required"
    with pytest.raises(ValueError, match="deploy apply --install"):
        tools.apply(install=False)
    assert calls == []
    original = t.model_dump_json()
    assert tools.apply(install=True)["session_memory"]["status"] == "ready"
    assert len(calls) == 2
    assert t.model_dump_json() == original  # desired topology unchanged
    assert tools.receipt.stat().st_mode & 0o777 == 0o600
    resolved = t.worker_config("compute")
    assert resolved.intelligence.session_memory.executable_sha256
    assert resolved.intelligence.semantic_navigation.dependency_sha256
    assert tools.apply(install=True)["semantic_navigation"]["status"] == "ready"
    tools.apply(install=False)
    assert len(calls) == 2
    old = tools.receipt.read_bytes()
    old_exe = Path(resolved.intelligence.session_memory.executable)
    # A failed second tool upgrade cannot activate the first new generation.
    data = t.model_dump(mode="json")
    data["intelligence"]["session_memory"]["version"] = "1.14.1"
    data["intelligence"]["semantic_navigation"]["version"] = "2.1.1"
    changed = Topology.model_validate(data)
    def fail(*args):
        raise RuntimeError("installation failed")
    upgrade = ManagedTools(changed, "compute", installers={**installers, "semantic_navigation": fail})
    with pytest.raises(RuntimeError, match="installation failed"):
        upgrade.apply(install=True)
    assert tools.receipt.read_bytes() == old
    assert old_exe.is_file()
    assert upgrade.status()["session_memory"]["status"] == "install_required"
    assert not list(upgrade.root.glob("session_memory-1.14.1-*"))
    assert not list(upgrade.root.glob("semantic_navigation-2.1.1-*"))
    old_exe.write_text("tampered")
    with pytest.raises(ValueError, match="digest mismatch"):
        t.worker_config("compute")
    # Explicit opt-out is valid even while the installed tool needs repair.
    assert t.worker_config("compute", skip_tools=("session_memory",)).intelligence.session_memory is None
    data["intelligence"]["session_memory"]["enabled"] = False
    data["intelligence"]["semantic_navigation"]["enabled"] = False
    disabled = Topology.model_validate(data)
    assert disabled.worker_config("compute").intelligence.session_memory is None
    assert not ManagedTools(disabled, "compute").managed()
    assert old_exe.exists()


def test_funes_download_validates_version_checksum_before_execution(tmp_path, monkeypatch):
    monkeypatch.setattr("modern_harness.managed_tools.platform.system", lambda: "Linux")
    monkeypatch.setattr("modern_harness.managed_tools.platform.machine", lambda: "x86_64")
    payload = b"synthetic release binary"
    import hashlib
    checksum = hashlib.sha256(payload).hexdigest()
    calls = []
    def fetch(url, dest, **kw):
        calls.append(url)
        assert url.startswith("https://huggingface.co/buckets/huggingface/funes/resolve/v1.14.0/")
        name = url.rsplit("/", 1)[1]
        dest.write_bytes({"VERSION": b"1.14.0\n", "SHA256SUMS": (checksum+"  funes-x86_64-linux\n").encode(),
                          "funes-x86_64-linux": payload}[name])
    def artifact(root, **kwargs):
        assert kwargs["download_models"] is True and kwargs["sha256"] == checksum
        assert kwargs["binary"].read_bytes() == payload
        return funes_fixture(FunesDeclaration(enabled=True), root)
    install_funes(FunesDeclaration(enabled=True), tmp_path, fetch=fetch, artifact=artifact)
    assert len(calls) == 3 and not (tmp_path / "funes-x86_64-linux").exists()
    calls.clear()
    with pytest.raises(ValueError, match="independent pinned"):
        install_funes(FunesDeclaration(enabled=True, sha256="f"*64), tmp_path, fetch=fetch, artifact=artifact)
    assert len(calls) == 2
    def corrupt(url, dest, **kw):
        fetch(url, dest, **kw)
        if url.endswith("/funes-x86_64-linux"):
            dest.write_bytes(b"corrupted")
    with pytest.raises(ValueError, match="digest mismatch"):
        install_funes(FunesDeclaration(enabled=True), tmp_path, fetch=corrupt, artifact=lambda *a, **k: pytest.fail("unverified execution"))
    with pytest.raises(ValueError, match="unique"):
        manifest_digest((checksum+"  binary\n")*2, "binary")


def test_release_download_restricts_redirects_and_size(tmp_path):
    def redirect(req):
        assert "authorization" not in req.headers
        return httpx.Response(302, headers={"location":"https://unrelated.example.test/payload"})
    out = tmp_path / "release"
    with pytest.raises(ValueError, match="origin"):
        download("https://huggingface.co/release", out, hosts=HF_HOSTS, limit=100,
                 transport=httpx.MockTransport(redirect))
    assert not out.exists()
    with pytest.raises(ValueError, match="size"):
        download("https://huggingface.co/release", out, hosts=HF_HOSTS, limit=2,
                 transport=httpx.MockTransport(lambda req: httpx.Response(200, content=b"oversized")))
    assert not out.exists()
    def valid(req):
        if req.url.host == "huggingface.co":
            return httpx.Response(302, headers={"location":"https://cdn-lfs.huggingface.co/release"})
        return httpx.Response(200, content=b"asset")
    download("https://huggingface.co/release", out, hosts=HF_HOSTS, limit=100,
             transport=httpx.MockTransport(valid))
    assert out.read_bytes() == b"asset"


def test_clangd_bundle_rejects_traversal_links_and_detects_resource_changes(tmp_path):
    archive = tmp_path / "bundle.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("clangd_18.1.3/bin/clangd", "fake executable")
        z.writestr("clangd_18.1.3/lib/clang/18/include/stddef.h", "header")
    root = tmp_path / "installed"
    assert extract_bundle(archive, root, "18.1.3") == root / "bin/clangd"
    before = tree_digest(root)
    (root / "lib/clang/18/include/stddef.h").write_text("changed")
    assert before != tree_digest(root)
    for name in ("clangd_18.1.3/../../outside", "/absolute"):
        with zipfile.ZipFile(archive, "w") as z:
            z.writestr(name, "bad")
        with pytest.raises(ValueError, match="Unsafe"):
            extract_bundle(archive, tmp_path / "rejected", "18.1.3")
        assert not (tmp_path / "rejected").exists()
    with zipfile.ZipFile(archive, "w") as z:
        link = zipfile.ZipInfo("clangd_18.1.3/link")
        link.create_system = 3
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        z.writestr(link, "/etc/passwd")
    with pytest.raises(ValueError, match="Unsafe"):
        extract_bundle(archive, tmp_path / "rejected", "18.1.3")


def test_controller_calls_tool_installer_only_on_agent_host(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    t = topology()
    native = SimpleNamespace(up=lambda services: [])
    c = Controller(t, "compute", native=native)
    c.native_plan = lambda **kwargs: []  # never start real Strata or exporter
    c.units = []  # never download real embedding model in fixture
    c.names = []
    calls = []
    def installer(spec, root):
        calls.append(spec.version)
        return funes_fixture(spec, root)
    c.tools.installer["session_memory"] = installer
    with pytest.raises(ValueError, match="deploy apply --install"):
        c.apply(source=ROOT)
    assert calls == [] and not c.manifest.exists()
    assert c.apply(source=ROOT, install=True)["intelligence_tools"]["session_memory"]["status"] == "ready"
    assert calls == ["1.14.0"]
    c.apply(daily=True)
    c.apply(source=ROOT, install=True)
    assert calls == ["1.14.0"]


def test_uv_bootstrap_uses_verified_wheel_and_only_native_executable(tmp_path, monkeypatch):
    from modern_harness.uv_install import install
    import hashlib
    monkeypatch.setattr("modern_harness.uv_install.platform.system", lambda: "Linux")
    monkeypatch.setattr("modern_harness.uv_install.platform.machine", lambda: "x86_64")
    filename = "uv-0.9.18-py3-none-manylinux_2_17_x86_64.manylinux2014_x86_64.whl"
    import io
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("uv-0.9.18.data/scripts/uv", '#!/bin/sh\nprintf "uv 0.9.18\\n"\n')
        z.writestr("../../unexpected", "not extracted")
    raw = buf.getvalue()
    sha = hashlib.sha256(raw).hexdigest()
    def fetch(url, dest, **kwargs):
        if url.endswith("/json"):
            dest.write_text(json.dumps({"info":{"name":"uv","version":"0.9.18"},"urls":[
                {"filename":filename,"digests":{"sha256":sha},"url":"https://files.pythonhosted.org/wheel"}]}))
        else:
            assert url == "https://files.pythonhosted.org/wheel"
            dest.write_bytes(raw)
    exe = Path(install("0.9.18", tmp_path, fetch=fetch))
    assert exe.is_file() and not (tmp_path / filename).exists()
    assert not (tmp_path.parent / "unexpected").exists()


def test_declarative_project_preparation_is_create_only(tmp_path):
    import yaml
    from modern_harness.intelligence_setup import prepare_navigation_project
    from modern_harness.workspaces import Selection, Checkout
    project = tmp_path / "repo"
    project.mkdir()
    select = Selection("app", (Checkout("app", project, "write"),))
    spec = SimpleNamespace(prepare_project=True)
    with pytest.raises(ValueError, match="compile_commands"):
        prepare_navigation_project(spec, select)
    (project / "compile_commands.json").write_text(json.dumps([{"directory":str(project), "file":"a.cpp", "arguments":["clang++","a.cpp"]}]))
    prepare_navigation_project(spec, select)
    config = project / ".serena/project.yml"
    assert yaml.safe_load(config.read_text()) == {"project_name":"app","language_servers":["cpp"],"read_only":True}
    config.write_text("# existing settings")
    prepare_navigation_project(spec, select)
    assert config.read_text() == "# existing settings"
    config.unlink()
    readonly = Selection("app", (Checkout("app", project, "read"),))
    with pytest.raises(ValueError, match="writable checkout"):
        prepare_navigation_project(spec, readonly)
    assert not config.exists()


def test_funes_prewarm_downloads_both_models_then_reuses_cache_offline(tmp_path, monkeypatch):
    from modern_harness.session_memory_setup import warm_models
    spec = funes_fixture(FunesDeclaration(enabled=True), tmp_path)
    monkeypatch.setenv("HARNESS_API_KEY", "never-forward")
    calls = []
    def runner(argv, cwd, timeout, *, max_output, output, env):
        assert "HARNESS_API_KEY" not in env and "HF_TOKEN" not in env
        assert env["HF_HUB_CACHE"] == spec.model_cache
        calls.append((argv[1:], env.get("HF_HUB_OFFLINE"), env["FUNES_HOME"]))
        if argv[1] == "--version":
            output.write(b"funes 1.14.0")
        return {"exit_code":0, "complete_output":True}
    warm_models(spec, download_models=True, run=runner)
    assert [a[0][0] for a in calls] == ["--version","index","index","recall","index","recall"]
    assert calls[3][1] is None and calls[4][1] == calls[5][1] == "1"
    assert calls[3][2] != calls[4][2] == calls[5][2]
