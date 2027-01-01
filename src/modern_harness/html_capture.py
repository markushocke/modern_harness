"""Optional standalone HTML capture adapter for a host-enrolled visual recipe.

Requires an explicitly installed Playwright/Chromium. It never installs or
downloads anything. Run inside the existing nono worker, not on the host.
"""
import argparse
import os
import tempfile
from pathlib import Path
from urllib.parse import unquote, urlsplit

from .visual_capture import relative_path
from .tool_telemetry import observe


LAUNCH_DETAILS = frozenset(("crashpad_database_unavailable", "native_namespace_unavailable",
    "native_sandbox_unavailable", "browser_dependency_unavailable", "browser_binary_unavailable", "browser_access_denied",
    "browser_launch_timeout", "browser_launch_other"))


class CaptureFailure(ValueError):
    def __init__(self, reason, message, *, detail=None):
        super().__init__(message)
        self.reason=reason
        self.detail=detail if isinstance(detail,str) and detail in LAUNCH_DETAILS else None


def launch_detail(error):
    """Report only a fixed category, never browser stderr or private paths."""
    message=str(error).lower()
    if "crashpad" in message and "--database is required" in message:
        return "crashpad_database_unavailable"
    if ("failed to move to new namespace" in message or "failed to unshare" in message
            or ("namespace" in message and "operation not permitted" in message)):
        return "native_namespace_unavailable"
    if ("no usable sandbox" in message or "without --no-sandbox is not supported" in message
            or "suid sandbox helper" in message):
        return "native_sandbox_unavailable"
    if "error while loading shared libraries" in message or "missing dependencies" in message:
        return "browser_dependency_unavailable"
    if "exec:" in message and ("not found" in message or "no such file or directory" in message):
        return "browser_binary_unavailable"
    if "permission denied" in message or "eacces" in message or "operation not permitted" in message:
        return "browser_access_denied"
    if "timeout" in message or "timed out" in message:
        return "browser_launch_timeout"
    return "browser_launch_other"


def browser_environment(root):
    """Private, disposable browser state within the already allowed capture output.

    Chromium's crash database uses the default config location, independently
    of Playwright's temporary --user-data-dir. Never grant the shared agent
    config hierarchy or inherit credentials/browser profiles.
    """
    env={k:v for k,v in os.environ.items() if k in ("PATH","LANG","LC_ALL","LC_CTYPE")}
    for variable, leaf in (("HOME","home"),("XDG_CONFIG_HOME","config"),
            ("XDG_DATA_HOME","data"),("XDG_CACHE_HOME","cache"),("XDG_STATE_HOME","state"),
            ("XDG_RUNTIME_DIR","run"),("TMPDIR","tmp")):
        path=root/leaf
        path.mkdir(mode=0o700)
        env[variable]=str(path)
    env["CHROME_CONFIG_HOME"]=env["XDG_CONFIG_HOME"]
    return env


def render(entry, output, browser_executable, times_ms=(0, 1000, 2000), width=1024, height=768, *, deterministic=False):
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise CaptureFailure("browser_missing","Playwright is not installed") from exc
    relative_path(entry)
    root = Path.cwd().resolve()
    page_path = (root / entry).resolve(strict=True)
    target = Path(output).resolve(strict=True)
    executable = Path(browser_executable)
    if (not page_path.is_relative_to(root) or not page_path.is_file()
            or page_path.suffix.lower() not in (".html", ".htm")
            or not target.is_dir() or not executable.is_absolute() or not executable.is_file()
            or not 1 <= len(times_ms) <= 16 or list(times_ms) != sorted(set(times_ms))
            or any(t < 0 or t > 60000 for t in times_ms)
            or not 320 <= width <= 1600 or not 240 <= height <= 1200):
        raise ValueError("Invalid local HTML capture arguments")
    failures = []
    with tempfile.TemporaryDirectory(prefix=".browser-runtime-",dir=target) as runtime, sync_playwright() as playwright:
        private_state=Path(runtime)
        env=browser_environment(private_state)
        # Keep Chromium's native sandbox on. No no-sandbox fallback; target
        # compatibility is an explicit operator acceptance gate.
        with observe("browser","launch"):
            try:
                browser = playwright.chromium.launch(executable_path=str(executable), headless=True,
                    chromium_sandbox=True, env=env, timeout=30_000, args=["--disable-background-networking",
                        "--disable-component-update", "--host-resolver-rules=MAP * ~NOTFOUND"])
            except Exception as exc:
                raise CaptureFailure("browser_launch_failed","Chromium could not start with its native sandbox",
                                     detail=launch_detail(exc)) from exc
        try:
            context = browser.new_context(viewport={"width": width, "height": height},
                                          service_workers="block", accept_downloads=False)
            def route(request):
                url = urlsplit(request.request.url)
                local=Path(unquote(url.path)).resolve() if url.scheme=="file" else None
                if (url.scheme in ("data", "blob", "about") or
                    (local is not None and local.is_relative_to(root) and not local.is_relative_to(private_state)
                     and not (target!=root and target.is_relative_to(root) and local.is_relative_to(target)))):
                    request.continue_()
                else:
                    failures.append("External or out-of-project resource")
                    request.abort()
            context.route("**/*", route)
            def websocket(socket):
                failures.append("WebSocket not allowed during capture")
                socket.close()
            context.route_web_socket("**/*", websocket)
            page = context.new_page()
            if deterministic:
                from datetime import datetime, timedelta, timezone
                fixed = datetime(2026, 1, 1, tzinfo=timezone.utc)
                page.clock.install(time=fixed)
                page.clock.pause_at(fixed + timedelta(seconds=1))
            page.on("pageerror", lambda _: failures.append("Page script exception"))
            page.on("requestfailed", lambda _: failures.append("Resource load failed"))
            page.on("console", lambda m: failures.append("Console error") if m.type == "error" else None)
            with observe("browser","navigate"):
                try:
                    page.goto(page_path.as_uri(), wait_until="load", timeout=30_000)
                    if deterministic:
                        page.clock.run_for(16)  # let the initial requestAnimationFrame paint
                except Exception as exc:
                    raise CaptureFailure("browser_navigation_failed","Local page navigation failed") from exc
                if failures or page.url != page_path.as_uri():
                    raise CaptureFailure("browser_page_failed","HTML capture failed: script/resource/navigation error")
            previous = 0
            for index, timestamp in enumerate(times_ms, 1):
                with observe("browser","snapshot"):
                    if deterministic:
                        if timestamp > previous:
                            page.clock.run_for(timestamp - previous)
                    else:
                        page.wait_for_timeout(timestamp - previous)
                    previous = timestamp
                    if failures or page.url != page_path.as_uri():
                        raise CaptureFailure("browser_page_failed","HTML capture failed: script/resource/navigation error")
                    # Fresh filenames expected by the spec; the enclosing worker
                    # enforces input digests, process deadline and image limits.
                    try:
                        page.screenshot(path=str(target / f"view-{index}.png"), timeout=15_000)
                    except Exception as exc:
                        raise CaptureFailure("browser_snapshot_failed","Local screenshot failed") from exc
            if failures:
                raise CaptureFailure("browser_page_failed","HTML capture reported errors")
            if deterministic:
                import hashlib, json
                captures = [{"time_ms": t, "file": f"view-{i}.png",
                             "sha256": hashlib.sha256((target / f"view-{i}.png").read_bytes()).hexdigest()}
                            for i, t in enumerate(times_ms, 1)]
                with observe("browser","webgl_probe"):
                    available = page.evaluate("""() => {
                        const canvas = document.createElement('canvas');
                        return !!(canvas.getContext('webgl2') || canvas.getContext('webgl'));
                    }""")
                (target / "capture.json").write_text(json.dumps({
                    "schema": 1, "clock": "playwright_virtual_time", "captures": captures,
                    "webgl_available": available, "functional_animation_verified": False
                }, indent=2))
        finally:
            with observe("browser","close"):
                browser.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("entry")
    parser.add_argument("output")
    parser.add_argument("--browser-executable", required=True)
    parser.add_argument("--times-ms", type=int, nargs="+", default=[0, 1000, 2000])
    parser.add_argument("--deterministic", action="store_true", help="Fixed virtual-clock captures and local digest manifest")
    parser.add_argument("--width", type=int, default=1024)
    parser.add_argument("--height", type=int, default=768)
    args = parser.parse_args()
    from uuid import UUID
    trace=os.getenv("HARNESS_CHECK_TRACE")
    parent=os.getenv("HARNESS_CHECK_PARENT")
    def capture():
        render(args.entry,args.output,args.browser_executable,args.times_ms,args.width,args.height,deterministic=args.deterministic)
    try:
        if trace and parent:
            with observe("browser","timeline",trace_id=UUID(trace),parent_span_id=UUID(parent)):
                capture()
        else:
            capture()
    except Exception as exc:
        # Metadata only, in the caller's fresh output directory. Never persist
        # Playwright's exception string (which may contain private paths).
        if args.deterministic:
            import json
            reason=exc.reason if isinstance(exc,CaptureFailure) else "capture_failed"
            try:
                with (Path(args.output)/"capture-failure.json").open("x") as handle:
                    detail=exc.detail if isinstance(exc,CaptureFailure) else None
                    json.dump({"reason":reason,**({"detail":detail} if detail else {})},handle)
            except OSError:
                pass
        raise


if __name__ == "__main__":
    main()
