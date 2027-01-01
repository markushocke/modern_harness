"""Adapter contract without installing a browser into CI or weakening sandboxing."""
import sys
from types import ModuleType, SimpleNamespace
import pytest
from modern_harness.html_capture import render


def test_standalone_capture_schedules_views_and_requires_sandbox(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "index.html").write_text("<html>fixture</html>")
    out = tmp_path / "out"
    out.mkdir()
    executable = tmp_path / "browser"
    executable.write_text("test-only")
    events = []
    handlers = {}
    monkeypatch.setenv("HARNESS_MODEL_KEY","fixture-not-a-real-credential")
    monkeypatch.setenv("CHROME_CONFIG_HOME","/unwritable/config")
    monkeypatch.setenv("XDG_CONFIG_HOME","/unwritable/config")
    monkeypatch.setenv("HOME","/unwritable/home")
    class Page:
        url = (tmp_path / "index.html").as_uri()
        def on(self, name, fn):
            handlers[name] = fn
        def goto(self, url, **kw):
            assert url == self.url and kw["wait_until"] == "load"
        def wait_for_timeout(self, ms):
            events.append(ms)
        def screenshot(self, path, **kw):
            from pathlib import Path
            Path(path).write_bytes(b"fixture")
    class Context:
        def route(self, glob, fn):
            handlers["route"] = fn
        def route_web_socket(self, glob, fn):
            handlers["ws"] = fn
        def new_page(self):
            return Page()
    class Browser:
        def new_context(self, **kw):
            assert kw["service_workers"] == "block"
            return Context()
        def close(self):
            events.append("closed")
    def launch(**kw):
        from pathlib import Path
        assert kw["chromium_sandbox"] and "--no-sandbox" not in kw["args"]
        env=kw["env"]
        assert "HARNESS_MODEL_KEY" not in env
        assert env["CHROME_CONFIG_HOME"]==env["XDG_CONFIG_HOME"]
        for name in ("HOME","XDG_CONFIG_HOME","XDG_CACHE_HOME","XDG_DATA_HOME","XDG_STATE_HOME","XDG_RUNTIME_DIR","TMPDIR"):
            path=Path(env[name])
            assert path.is_relative_to(out) and path.is_dir() and path.stat().st_mode & 0o777==0o700
            (path/"write-probe").write_text("private")
        return Browser()
    class Playwright:
        def __enter__(self):
            return SimpleNamespace(chromium=SimpleNamespace(launch=launch))
        def __exit__(self, *args):
            pass
    fake = ModuleType("playwright.sync_api")
    fake.sync_playwright = Playwright
    monkeypatch.setitem(sys.modules, "playwright.sync_api", fake)
    render("index.html", out, str(executable), (100, 1000, 2000))
    assert events == [100, 900, 1000, "closed"]
    assert sorted(p.name for p in out.iterdir()) == ["view-1.png", "view-2.png", "view-3.png"]
    decisions=[]
    for path in (tmp_path/"index.html",out/"view-1.png"):
        handlers["route"](SimpleNamespace(request=SimpleNamespace(url=path.as_uri()),
            continue_=lambda:decisions.append("allowed"),abort=lambda:decisions.append("blocked")))
    assert decisions==["allowed","blocked"]
    with pytest.raises(ValueError):
        render("../outside.html", out, str(executable))


def test_virtual_clock_covers_entire_twenty_second_loop(monkeypatch, tmp_path):
    import json
    from pathlib import Path
    monkeypatch.chdir(tmp_path)
    (tmp_path/"index.html").write_text("<html>fixture</html>")
    out=tmp_path/"out"
    out.mkdir()
    browser=tmp_path/"chromium"
    browser.write_text("fixture")
    advances=[]
    class Clock:
        def install(self, **kw): pass
        def pause_at(self, *args): pass
        def run_for(self, ms): advances.append(ms)
    class Page:
        url=(tmp_path/"index.html").as_uri()
        clock=Clock()
        def on(self,*args): pass
        def goto(self,*args,**kwargs): pass
        def screenshot(self,path,**kwargs):
            Path(path).write_bytes(str(sum(advances)).encode())
        def evaluate(self,script): return True
    class Context:
        def route(self,*args): pass
        def route_web_socket(self,*args): pass
        def new_page(self): return Page()
    class Browser:
        def new_context(self,**kwargs): return Context()
        def close(self): pass
    class Playwright:
        def __enter__(self):
            def launch(**kwargs):
                assert kwargs["chromium_sandbox"]
                return Browser()
            return SimpleNamespace(chromium=SimpleNamespace(launch=launch))
        def __exit__(self,*args): pass
    fake=ModuleType("playwright.sync_api")
    fake.sync_playwright=Playwright
    monkeypatch.setitem(sys.modules,"playwright.sync_api",fake)
    from uuid import uuid4
    from modern_harness.project_events import EventStore
    from modern_harness.project_namespace import ProjectGeneration
    from modern_harness.tool_collector import collect_tools
    from modern_harness.tool_telemetry import observe
    runtime=tmp_path/"runtime"
    (runtime/"agent").mkdir(parents=True)
    store=EventStore(runtime/"events.db",ProjectGeneration(project_id=uuid4(),generation=1))
    session,trace,parent=uuid4(),uuid4(),uuid4()
    with collect_tools(store,session,runtime,expect_opencode=False):
        with observe("browser","timeline",trace_id=trace,parent_span_id=parent):
            render("index.html",out,str(browser),[0,4000,8000,12000,16000,20000],deterministic=True)
    rows,_=store.snapshot()
    browser_events=[r for r in rows if r["component"]=="browser"]
    timeline=next(r for r in browser_events if r["stage"]=="timeline" and r["outcome"]=="started")
    assert timeline["parent_span_id"]==str(parent)
    assert all(r["trace_id"]==str(trace) for r in browser_events)
    assert {r["stage"] for r in browser_events}=={"timeline","launch","navigate","snapshot","webgl_probe","close"}
    assert sum(r["stage"]=="snapshot" and r["outcome"]=="completed" for r in browser_events)==6
    assert not any(r["stage"]=="opencode_hook_coverage" for r in rows)
    manifest=json.loads((out/"capture.json").read_text())
    assert advances==[16,4000,4000,4000,4000,4000]
    assert [row["time_ms"] for row in manifest["captures"]]==[0,4000,8000,12000,16000,20000]
    assert not manifest["functional_animation_verified"]



@pytest.mark.parametrize("error,expected",[
    ("chrome_crashpad_handler: --database is required","crashpad_database_unavailable"),
    ("Failed to move to new namespace: Operation not permitted","native_namespace_unavailable"),
    ("No usable sandbox!","native_sandbox_unavailable"),
    ("error while loading shared libraries: fixture.so","browser_dependency_unavailable"),
    ("exec: /fixture/chromium: not found","browser_binary_unavailable"),
    ("Permission denied","browser_access_denied"),
    ("Timeout 30000ms exceeded","browser_launch_timeout"),
    ("arbitrary /private/path","browser_launch_other"),
])
def test_launch_failure_categories_are_metadata_only(error,expected):
    from modern_harness.html_capture import CaptureFailure, launch_detail
    result=CaptureFailure("browser_launch_failed","Browser launch failed",detail=launch_detail(RuntimeError(error)))
    assert result.detail==expected and error not in str(result)


def test_failed_launch_cleans_private_browser_state(tmp_path,monkeypatch):
    from modern_harness.html_capture import CaptureFailure
    monkeypatch.chdir(tmp_path)
    (tmp_path/"index.html").write_text("fixture")
    exe=tmp_path/"browser";exe.write_text("fixture")
    out=tmp_path/"out";out.mkdir()
    def launch(**kw):
        assert kw["chromium_sandbox"] is True
        raise RuntimeError("chrome_crashpad_handler: --database is required: /private/path")
    class Playwright:
        def __enter__(self):
            return SimpleNamespace(chromium=SimpleNamespace(launch=launch))
        def __exit__(self,*args):pass
    fake=ModuleType("playwright.sync_api");fake.sync_playwright=Playwright
    monkeypatch.setitem(sys.modules,"playwright.sync_api",fake)
    with pytest.raises(CaptureFailure) as failure:
        render("index.html",out,str(exe),(0,))
    assert failure.value.detail=="crashpad_database_unavailable"
    assert not list(out.iterdir())
