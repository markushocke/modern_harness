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
        assert kw["chromium_sandbox"] and "--no-sandbox" not in kw["args"]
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
    render("index.html",out,str(browser),[0,4000,8000,12000,16000,20000],deterministic=True)
    manifest=json.loads((out/"capture.json").read_text())
    assert advances==[16,4000,4000,4000,4000,4000]
    assert [row["time_ms"] for row in manifest["captures"]]==[0,4000,8000,12000,16000,20000]
    assert not manifest["functional_animation_verified"]
