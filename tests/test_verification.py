import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from modern_harness.verification import VerificationSpec, execute, junit_counts, verify_inside
from modern_harness.worker_agent import sandbox_command
from modern_harness.worker_config import WorkerConfig
from modern_harness.workspaces import single


def xml_command(xml, code=0):
    return [sys.executable, "-c",
            "from pathlib import Path; import sys; Path(sys.argv[1]).write_text(sys.argv[2]); sys.exit(int(sys.argv[3]))",
            "{junit}", xml, str(code)]


def test_gate_accepts_only_executed_passed_cases(tmp_path):
    passed = '<testsuite tests="1" failures="0" errors="0"><testcase name="real-step"/></testsuite>'
    result = verify_inside(VerificationSpec(test=xml_command(passed)), tmp_path)
    assert result["passed"] and result["junit"]["tests"] == 1
    assert not list(tmp_path.glob(".harness-verify-*"))
    for data, code in [
        ('<testsuite tests="0"/>', 0),
        ('<testsuite tests="1"><testcase><skipped/></testcase></testsuite>', 0),
        ('<testsuite tests="1"><testcase><failure/></testcase></testsuite>', 0),
        ('<testsuite tests="2"><testcase/></testsuite>', 0),
        (passed, 1),
    ]:
        assert not verify_inside(VerificationSpec(test=xml_command(data, code)), tmp_path)["passed"]
    assert not verify_inside(VerificationSpec(test=[sys.executable, "-c", "pass", "{junit}"]), tmp_path)["passed"]
    build_failed = verify_inside(VerificationSpec(build=[sys.executable, "-c", "raise SystemExit(4)"],
                                                   test=xml_command(passed)), tmp_path)
    assert build_failed["build"]["exit_code"] == 4 and build_failed["test"] is None
    with pytest.raises(ValueError):
        VerificationSpec(test=[sys.executable, "-c", "pass"])


def test_real_pytest_junit_and_test_failure(tmp_path):
    # Execute a real independent pytest session, not a prewritten JUnit report.
    test = tmp_path / "test_real.py"
    test.write_text("def test_one():\n    assert 2 + 3 == 5\n")
    spec = VerificationSpec(test=[sys.executable, "-m", "pytest", "-q", "--junitxml", "{junit}", str(test)])
    assert verify_inside(spec, tmp_path)["passed"]
    test.write_text("def test_one():\n    assert 2 + 3 == 99\n")
    result = verify_inside(spec, tmp_path)
    assert not result["passed"] and result["junit"]["failures"] == 1
    assert result["test"]["exit_code"] != 0


def test_budget_termination(tmp_path):
    out = execute([sys.executable, "-c", "print('x' * 10000)"], tmp_path, 5, max_output=100)
    assert out["termination"] == "output_limit" and not out["complete_output"]
    late = execute([sys.executable, "-c", "import time; time.sleep(20)"], tmp_path, 0.1)
    assert late["termination"] == "timeout" and not late["complete_output"]


def test_verification_nono_is_offline_and_no_cache(tmp_path, monkeypatch):
    cfg = WorkerConfig.model_validate({"server": {"host": "nas.example.internal"}, "agent": {}})
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    monkeypatch.setattr("modern_harness.worker_agent.executable", lambda name: "/usr/bin/" + name)
    monkeypatch.setattr("modern_harness.worker_agent.managed_cache", lambda: tmp_path / "cache")
    path = tmp_path / "spec"
    argv = sandbox_command(cfg, single(repo), path, canary_path=tmp_path / "socket", verification=True)
    assert "--block-net" in argv and "--allow-domain" not in argv
    assert str(tmp_path / "cache") not in argv
    assert "--allow-unix-socket" not in argv
    assert argv[-2:] == ["_verify", str(path / "verification.json")]
    with pytest.raises(ValueError):
        sandbox_command(cfg, single(repo), path, canary_path=tmp_path / "socket", verification=True, check=True)


def test_no_stale_junit_or_unsafe_xml(tmp_path):
    report = tmp_path / "test.xml"
    report.write_text('<!DOCTYPE foo [<!ENTITY x "x">]><testsuite tests="0"/>')
    with pytest.raises(ValueError):
        junit_counts(report)
    safe = tmp_path / "outside.xml"
    safe.write_text('<testsuite><testcase/></testsuite>')
    report.unlink()
    report.symlink_to(safe)
    with pytest.raises(ValueError):
        junit_counts(report)
