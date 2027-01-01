"""Public package boundary and approved toolchain; no real downloads."""
import base64
import hashlib
import json
import io
from pathlib import Path
import socket
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest

from modern_harness.package_broker import acquire, download, serve_packages, PackageRequest
from modern_harness.project_tools import tool_shims
from modern_harness.project_capabilities import Capabilities, project_config
from modern_harness.project_runtime import prepare, use
from modern_harness.worker_config import WorkerConfig
from modern_harness.worker_agent import sandbox_command
from modern_harness.workspaces import Selection, Checkout

PAYLOAD = b"fixture not an executable archive"
WHEEL = "fixture-1.0-py3-none-any.whl"
NPM_PATH = "/three/-/three-0.160.0.tgz"
PYPI_PATH = "/packages/aa/bb/" + "a"*60 + "/" + WHEEL


def transport(*, tampered=False, foreign=False, redirected=False, pypi=False):
    seen = []
    def handler(req):
        seen.append((req.method, str(req.url)))
        assert req.method == "GET"
        assert not req.headers.get("authorization")
        if req.url.host == "registry.npmjs.org" and req.url.path == "/three/0.160.0":
            return httpx.Response(200, json={"name":"three","version":"0.160.0","dist":{
                "tarball": "https://" + ("example.invalid" if foreign else "registry.npmjs.org") + NPM_PATH,
                "integrity": "sha512-" + base64.b64encode(hashlib.sha512(PAYLOAD).digest()).decode()}})
        if req.url.host == "pypi.org":
            return httpx.Response(200, json={"info":{"name":"fixture","version":"1.0"},"urls":[{
                "packagetype":"bdist_wheel", "filename":WHEEL, "yanked":False,
                "url":"https://files.pythonhosted.org"+PYPI_PATH,
                "size":len(PAYLOAD), "digests":{"sha256":hashlib.sha256(PAYLOAD).hexdigest()}}]})
        assert req.url.host in ("registry.npmjs.org","files.pythonhosted.org")
        if redirected:
            return httpx.Response(302, headers={"Location":"http://127.0.0.1/private"})
        return httpx.Response(200, content=(b"x"*len(PAYLOAD) if tampered else PAYLOAD))
    return httpx.MockTransport(handler),seen


@pytest.mark.parametrize("source,name,version", [("npm","three","0.160.0"),("pypi","fixture","1.0")])
def test_real_local_socket_verified_project_cache(tmp_path, source, name, version):
    http, seen = transport()
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM):
            pass
    except PermissionError:
        pytest.skip("Development environment blocks AF_UNIX; target runtime qualification required")
    with serve_packages([source], transport=http) as server:
        result = download(server, tmp_path, source, name, version)
        assert result["sha256"] == hashlib.sha256(PAYLOAD).hexdigest()
        assert Path(result["path"]).read_bytes() == PAYLOAD
        assert Path(result["path"]).is_relative_to(tmp_path / "packages")
        assert len(seen) == 2
        # The source choice cannot be expanded by a sandbox client.
        other = "pypi" if source == "npm" else "npm"
        assert "error" in download(server,tmp_path,other,"fixture","1.0.0")
        assert len(seen) == 2
    assert not Path(server).exists()


@pytest.mark.parametrize("failure", ["tampered","foreign","redirected"])
def test_npm_bad_artifact_is_not_returned(failure):
    http, seen = transport(**{failure:True})
    with pytest.raises((ValueError,httpx.HTTPError)):
        acquire(PackageRequest(source="npm",name="three",version="0.160.0"),transport=http)
    assert all("127.0.0.1" not in url and "example.invalid" not in url for _,url in seen)


def test_pypi_integrity_and_filename_selection():
    http, seen = transport(tampered=True)
    with pytest.raises(ValueError,match="integrity"):
        acquire(PackageRequest(source="pypi",name="fixture",version="1.0"),transport=http)
    http, seen = transport()
    result,data = acquire(PackageRequest(source="pypi",name="fixture",version="1.0",
                           filename="other-1.0-py3-none-any.whl"),transport=http)
    assert not data and result["wheels"] == [WHEEL] and len(seen)==1


def test_reject_coordinates_and_url_injection_without_network():
    http, seen = transport()
    for name in ("https://example.invalid/path","../secret","foo?bar=baz","@scope/private/secret"):
        with pytest.raises(ValueError):
            acquire(PackageRequest(source="npm",name=name,version="1.0.0"),transport=http)
    assert not seen


def config(tools=None, sources=()):
    return WorkerConfig.model_validate({
        "server":{"gateway":"http://fixture.example:4000/v1","knowledge":"http://fixture.example:8001"},
        "agent":{"tools":tools or {},"package_sources":sources}
    })


def test_owner_and_project_must_both_approve_sources_and_tool_aliases(tmp_path):
    project = tmp_path / "checkout"
    project.mkdir()
    selection = Selection("app",(Checkout("app",project,"write"),))
    spec=config({"node":"/usr/bin/nodejs"}, ["npm"])
    def policy(**kwargs):
        from modern_harness.iteration_checks import CheckPolicy
        return SimpleNamespace(capabilities=Capabilities(**kwargs), selection=lambda: selection,checks=CheckPolicy())
    cfg,effective=project_config(spec,policy())
    assert cfg.agent.package_sources == () and effective["tools"]==["node"]
    cfg,effective=project_config(spec,policy(package_sources=["npm"],tools=[]))
    assert cfg.agent.package_sources==("npm",) and not cfg.agent.tools
    with pytest.raises(ValueError,match="both deployment and project"):
        project_config(spec,policy(package_sources=["pypi"]))
    with pytest.raises(ValueError,match="subset"):
        project_config(spec,policy(tools=["git"]))
    with pytest.raises(ValueError):
        config({"env":"/usr/bin/env"})
    with pytest.raises(ValueError):
        config({"node":"relative/node"})


def test_exact_tool_grants_and_package_socket_only_for_interactive(tmp_path,monkeypatch):
    binary=tmp_path/"host-install/nodejs"
    binary.parent.mkdir()
    binary.write_text("test-only executable")
    binary.chmod(0o755)
    cfg=config({"node":str(binary)},["npm"])
    monkeypatch.setattr("modern_harness.worker_agent.executable",lambda name:"/usr/bin/"+name)
    monkeypatch.setenv("XDG_CONFIG_HOME",str(tmp_path/"host-config"))
    profile=tmp_path/"host-config/nono/profiles/harness-opencode.json"
    profile.parent.mkdir(parents=True)
    profile.write_text("{}")
    project=tmp_path/"checkout"
    project.mkdir()
    selection=Selection("app",(Checkout("app",project,"write"),))
    spec=tmp_path/"config"
    spec.mkdir()
    broker=str(tmp_path/"broker.sock")
    with use(tmp_path/"registry/id/generation-1"):
        prepare()
        argv=sandbox_command(cfg,selection,spec,canary_path=tmp_path/"canary",
                             package_socket=broker,lan_socket=tmp_path/"bridge.sock")
        assert (spec/"toolchain/node").resolve()==binary
        files={Path(argv[i+1]) for i,a in enumerate(argv) if a=="--read-file"}
        roots={Path(argv[i+1]) for i,a in enumerate(argv) if a in ("--allow","--read")}
        assert binary in files and not any(binary.is_relative_to(r) for r in roots)
        sockets={argv[i+1] for i,a in enumerate(argv) if a=="--allow-unix-socket"}
        assert sockets=={broker,str(tmp_path/"bridge.sock")}
        assert not any("registry.npmjs.org" in arg or "pypi.org" in arg for arg in argv)
        assert any(arg.startswith("PATH="+str(spec/"toolchain")) for arg in argv)
        assert "NPM_CONFIG_IGNORE_SCRIPTS=true" in argv and "PIP_NO_INDEX=1" in argv
        with pytest.raises(ValueError,match="restricted"):
            sandbox_command(cfg,selection,spec,canary_path=tmp_path/"canary",
                            verification=True,package_socket=broker)
        check=sandbox_command(cfg,selection,spec,canary_path=tmp_path/"canary",check=True)
        assert broker not in check and str(binary) not in check
        qualify=sandbox_command(cfg,selection,spec,canary_path=tmp_path/"canary",check=True,
                                qualification=True,package_socket=broker)
        assert broker in qualify and str(binary) in qualify
        assert "_agent_check" in qualify and "_agent_start" not in qualify
        assert set(qualify[i+1] for i,a in enumerate(qualify) if a=="--allow-unix-socket")=={broker}
        assert set(qualify[i+1] for i,a in enumerate(qualify) if a=="--allow-domain")==set(
                   check[i+1] for i,a in enumerate(check) if a=="--allow-domain")
        with pytest.raises(ValueError,match="actual project check"):
            sandbox_command(cfg,selection,spec,canary_path=tmp_path/"canary",qualification=True)


def test_toolchain_rejects_writable_binary(tmp_path):
    path=tmp_path/"node"
    path.touch(mode=0o777)
    path.chmod(0o777)
    with pytest.raises(ValueError,match="owner-controlled"):
        tool_shims(tmp_path,{"node":str(path)})


@pytest.mark.parametrize("source,name,version", [("npm","three","0.160.0"),("pypi","fixture","1.0")])
def test_protocol_and_cache_with_socket_double(tmp_path, monkeypatch, source, name, version):
    from modern_harness import package_broker as broker
    http, seen = transport()
    class Owner:
        sources={source}
        attempts=bytes=0
        transport=http
        def charge(self,n):
            self.bytes+=n
            assert self.bytes<=broker.MAX_SESSION_BYTES
    owner=Owner()
    class HandlerDouble:
        request=SimpleNamespace(settimeout=lambda _:None)
        rfile=None
        wfile=None
        server=owner
    class ClientDouble:
        def __enter__(self): return self
        def __exit__(self,*args): pass
        def settimeout(self,_): pass
        def connect(self,path): assert path=="fixture.sock"
        def sendall(self,data):
            req=HandlerDouble()
            req.rfile=io.BytesIO(data)
            req.wfile=io.BytesIO()
            broker.Handler.handle(req)
            self.response=req.wfile.getvalue()
        def makefile(self,_): return io.BytesIO(self.response)
    monkeypatch.setattr(broker.socket,"socket",lambda *_:ClientDouble())
    result=download("fixture.sock",tmp_path,source,name,version)
    assert Path(result["path"]).read_bytes()==PAYLOAD
    assert len(seen)==2 and owner.bytes>len(PAYLOAD)
    wrong="pypi" if source=="npm" else "npm"
    assert "error" in download("fixture.sock",tmp_path,wrong,"fixture","1.0.0")
    assert len(seen)==2


def test_mcp_package_tool_requires_enabled_broker(tmp_path):
    import asyncio
    from modern_harness.worker_mcp import WorkerKnowledge, build_mcp, TOOLS
    worker=WorkerKnowledge(tmp_path,"http://fixture.example:8001","fixture-key",
                           selection=Selection("app",(Checkout("app",tmp_path,"write"),)))
    calls=[]
    def fetch(*args):
        calls.append(args)
        return {"sha256":"a"*64,"path":"fixture"}
    off=build_mcp(worker)
    assert "fetch_public_package" not in {t.name for t in asyncio.run(off.list_tools())}
    on=build_mcp(worker,packages=fetch)
    assert "fetch_public_package" in {t.name for t in asyncio.run(on.list_tools())}
    asyncio.run(on.call_tool("fetch_public_package",{"source":"npm","name":"three","version":"0.160.0"}))
    assert calls==[("npm","three","0.160.0",None)]


def test_host_package_trace_correlates_to_mcp_and_no_raw_query_in_events(tmp_path,monkeypatch):
    from modern_harness import package_broker as broker
    from modern_harness.project_events import EventStore
    from modern_harness.project_namespace import ProjectGeneration
    from modern_harness.tool_telemetry import observe
    from modern_harness.tool_collector import collect_tools
    runtime=tmp_path/"runtime"
    project=ProjectGeneration(project_id=uuid4(),generation=1)
    session=uuid4()
    monkeypatch.setenv("HARNESS_PROJECT_ID",str(project.project_id))
    monkeypatch.setenv("HARNESS_PROJECT_GENERATION_NUMBER","1")
    monkeypatch.setenv("HARNESS_PROJECT_SESSION_ID",str(session))
    http,_=transport()
    class Owner:
        sources={"npm"}
        attempts=bytes=0
        transport=http
        def charge(self,n): self.bytes+=n
    owner=Owner()
    class Client:
        def __enter__(self): return self
        def __exit__(self,*args): pass
        def settimeout(self,_): pass
        def connect(self,_): pass
        def sendall(self,data):
            req=SimpleNamespace(request=SimpleNamespace(settimeout=lambda _:None),
                rfile=io.BytesIO(data),wfile=io.BytesIO(),server=owner)
            broker.Handler.handle(req)
            self.response=req.wfile.getvalue()
        def makefile(self,_): return io.BytesIO(self.response)
    # Construct collector before replacing socket; collector's journal is independent.
    with use(runtime):
        prepare()
        store=EventStore(runtime/"events.db",project)
        with collect_tools(store,session,runtime,expect_opencode=False):
            monkeypatch.setattr(broker.socket,"socket",lambda *_:Client())
            with observe("mcp_knowledge","fetch_public_package",producer="sandbox_mcp"):
                assert "path" in download("fixture",runtime/"cache","npm","three","0.160.0")
        rows,_=store.snapshot()
        child=[r for r in rows if r["component"]=="packages" and r["stage"]=="package_npm"]
        parent=[r for r in rows if r["producer"]=="sandbox_mcp" and r["stage"]=="fetch_public_package"]
        assert len(child)==2 and len(parent)==2
        assert {r["trace_id"] for r in child+parent}=={parent[0]["trace_id"]}
        assert all(r["parent_span_id"]==parent[0]["span_id"] for r in child)
        assert not any("three" in json.dumps(r) or "0.160.0" in json.dumps(r) for r in child)
