"""Explicit offline build/test evidence, using the existing nono launch boundary.

Only an operator selects argv and the test runner. Exit codes and a fresh JUnit
report are evidence of that invocation, not proof of correctness or attestation
against a malicious build/test executable. Never ingest raw test output.
"""
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import selectors
import signal
import socket
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET

from pydantic import BaseModel, ConfigDict, Field, model_validator

MAX_OUTPUT = 32 * 1024 * 1024
MAX_JUNIT = 4 * 1024 * 1024
MAX_REPORT = 64 * 1024


class VerificationSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    build: list[str] | None = Field(default=None, min_length=1, max_length=100)
    test: list[str] = Field(min_length=1, max_length=100)
    timeout_seconds: int = Field(default=900, ge=1, le=7200)
    show_output: bool = False

    @model_validator(mode="after")
    def valid_commands(self):
        for command in (self.build, self.test):
            if command is not None and any(not arg or len(arg) > 4096 or "\0" in arg for arg in command):
                raise ValueError("Invalid verification argv")
        if self.test.count("{junit}") != 1 or (self.build and "{junit}" in self.build):
            raise ValueError("Test argv must include one standalone {junit} output path placeholder")
        return self


def load_spec(path):
    path = Path(path)
    if path.stat().st_size > MAX_REPORT:
        raise ValueError("Verification spec too large")
    return VerificationSpec.model_validate_json(path.read_bytes())


def stamp():
    return datetime.now(timezone.utc).isoformat()


def kill_group(proc):
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    proc.wait()


def execute(argv, cwd, timeout, *, max_output=MAX_OUTPUT, show_output=False):
    """Run argv without shell, bound elapsed time and streamed output, reap owned group."""
    started = time.monotonic()
    digest = hashlib.sha256()
    size = 0
    reason = None
    try:
        proc = subprocess.Popen(argv, cwd=cwd, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                start_new_session=True, bufsize=0)
    except OSError as exc:
        return {"exit_code": None, "duration_seconds": time.monotonic() - started,
                "output_sha256": digest.hexdigest(), "output_bytes": 0,
                "complete_output": False, "termination": "start_failed", "errno": exc.errno}
    try:
        with selectors.DefaultSelector() as selector:
            selector.register(proc.stdout, selectors.EVENT_READ)
            while selector.get_map():
                remaining = timeout - (time.monotonic() - started)
                if remaining <= 0:
                    reason = "timeout"
                    break
                for key, _ in selector.select(remaining):
                    block = os.read(key.fd, 65536)
                    if not block:
                        selector.unregister(key.fileobj)
                        break
                    digest.update(block)
                    size += len(block)
                    if show_output:
                        sys.stderr.buffer.write(block)
                        sys.stderr.buffer.flush()
                    if size > max_output:
                        reason = "output_limit"
                        break
                if reason:
                    break
        if reason is None:
            try:
                proc.wait(timeout=max(0.001, timeout - (time.monotonic() - started)))
            except subprocess.TimeoutExpired:
                reason = "timeout"
    finally:
        # Even if the main child returned, do not leave background descendants
        # of the explicit build/test invocation in the sandbox process group.
        kill_group(proc)
        proc.stdout.close()
    return {"exit_code": proc.returncode, "duration_seconds": time.monotonic() - started,
            "output_sha256": digest.hexdigest(), "output_bytes": size,
            "complete_output": reason is None, "termination": reason}


def junit_counts(path):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_JUNIT:
        raise ValueError("Missing or oversized fresh JUnit report")
    raw = path.read_bytes()
    if len(raw) > MAX_JUNIT or b"<!DOCTYPE" in raw.upper() or b"<!ENTITY" in raw.upper():
        raise ValueError("Invalid JUnit report")
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        raise ValueError("Malformed JUnit report") from exc
    if root.tag not in ("testsuite", "testsuites"):
        raise ValueError("Expected JUnit testsuite(s)")
    cases = list(root.iter("testcase"))
    counts = {"tests": len(cases), "failures": 0, "errors": 0, "skipped": 0}
    for case in cases:
        for tag, field in (("failure", "failures"), ("error", "errors"), ("skipped", "skipped")):
            counts[field] += int(case.find(tag) is not None)
    # Validate declared counts on nested suites as well, including disabled cases.
    for suite in (root, *root.iter("testsuite")):
        subset = list(suite.iter("testcase"))
        expected = {"tests": len(subset), **{
            field: sum(case.find(tag) is not None for case in subset)
            for tag, field in (("failure", "failures"), ("error", "errors"), ("skipped", "skipped"))
        }}
        for field, value in expected.items():
            if field in suite.attrib and int(suite.attrib[field]) != value:
                raise ValueError("JUnit declared and actual counts disagree")
        if int(suite.attrib.get("disabled", "0")):
            raise ValueError("JUnit reports disabled test cases")
    if any(case.attrib.get("status", "").lower() in ("notrun", "disabled") for case in cases):
        raise ValueError("JUnit contains unexecuted test cases")
    return {**counts, "junit_sha256": hashlib.sha256(raw).hexdigest()}


def succeeded(result):
    return result is not None and result["exit_code"] == 0 and result["termination"] is None


def verify_inside(spec, cwd):
    """Uses the actual commands and a unique report directory; called only after IPC check."""
    start = stamp()
    root = Path(cwd).resolve()
    # Temporary output lives inside the expressly writable primary checkout.
    # No previous report can accidentally satisfy today's test gate.
    with tempfile.TemporaryDirectory(prefix=".harness-verify-", dir=root) as folder:
        report = Path(folder) / "junit.xml"
        build = execute(spec.build, root, spec.timeout_seconds, show_output=spec.show_output) if spec.build else None
        test = None
        counts = None
        problem = None
        if spec.build is None or succeeded(build):
            argv = [str(report) if arg == "{junit}" else arg for arg in spec.test]
            test = execute(argv, root, spec.timeout_seconds, show_output=spec.show_output)
            try:
                counts = junit_counts(report)
            except ValueError as exc:
                problem = str(exc)
        else:
            problem = "Build failed; tests not executed"
        passed = bool(succeeded(test) and counts and counts["tests"] > 0 and
                      not any(counts[key] for key in ("failures", "errors", "skipped")))
        if not passed and problem is None:
            problem = "Failed, skipped or zero test cases, or incomplete test execution"
    return {"started_at": start, "completed_at": stamp(), "build": build, "test": test,
            "junit": counts, "passed": passed, "problem": problem}


def save_report(report, directory):
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, filename = tempfile.mkstemp(prefix="verification-", suffix=".json", dir=directory)
    with os.fdopen(fd, "w") as stream:
        json.dump(report, stream, indent=2)
        stream.write("\n")
    return filename


def verify(cfg, config_path, selection, spec):
    """Host orchestrator. Never run the build/test command directly on the host."""
    from .worker_agent import validate_launch, sandbox_command, runtime_env, managed_cache
    from .worker_services import state_dir
    from .code_graph import snapshot

    if selection.get().access != "write":
        raise ValueError("Verification requires a writable primary checkout for build and JUnit output")
    validate_launch(cfg, config_path, selection, require_key=False)
    before = snapshot(selection, cache=managed_cache())
    # No credentials are needed in this offline execution mode.
    env = runtime_env(with_key=False)
    env["HARNESS_WORKSPACE"] = selection.encode()
    folder = state_dir()
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="verify-", dir=folder) as temp, \
         tempfile.TemporaryDirectory(prefix="mh-ipc-", dir="/tmp") as canary_dir, \
         socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as canary:
        config_dir = Path(temp)
        spec_file = config_dir / "verification.json"
        spec_file.write_text(spec.model_dump_json())
        spec_file.chmod(0o600)
        path = str(Path(canary_dir) / "host.sock")
        canary.bind(path)
        canary.listen(1)
        env["HARNESS_IPC_CANARY"] = path
        command = sandbox_command(cfg, selection, config_dir, canary_path=path, verification=True)
        proc = subprocess.run(command, cwd=selection.cwd, env=env, stdout=subprocess.PIPE,
                              timeout=2 * spec.timeout_seconds + 120)
        if proc.returncode != 0:
            raise RuntimeError(f"Offline nono verification wrapper failed ({proc.returncode})")
        if len(proc.stdout) > MAX_REPORT:
            raise RuntimeError("Unexpected verification wrapper output")
        result = json.loads(proc.stdout)
    after = snapshot(selection, cache=managed_cache())
    report = {"schema": 1, "spec_sha256": hashlib.sha256(spec.model_dump_json().encode()).hexdigest(),
              "spec": spec.model_dump(), "input_before": before, "input_after": after,
              "inputs_unchanged": before == after, "execution": result,
              "verified": bool(result["passed"] and before == after),
              "boundary": "offline nono; operator-selected commands",
              "limitations": "Tracked approved files and root compilation databases only; not a signed attestation"}
    report["report_file"] = save_report(report, folder / "verification")
    return report


def run_inside(spec_file):
    from .worker_agent import check_ipc
    from .workspaces import decode
    check_ipc()
    selection = decode(os.getenv("HARNESS_WORKSPACE"), Path.cwd())
    print(json.dumps(verify_inside(load_spec(spec_file), selection.cwd)))
