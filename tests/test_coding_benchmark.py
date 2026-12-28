import json
import subprocess
import sys
from types import SimpleNamespace

import httpx
import pytest

from modern_harness.coding_benchmark import compare, load_cases
from modern_harness.verification import verify_inside
from modern_harness.workspaces import single


def test_paired_code_benchmark_runs_independent_tests_and_preserves_inputs(tmp_path, monkeypatch):
    monkeypatch.setenv("HARNESS_API_KEY", "ordinary-fixture-key")
    monkeypatch.setenv("HARNESS_GATEWAY_ADMIN_KEY", "independent-fixture-key")
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    project = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", str(project)], check=True)
    (project / "reference.cpp").write_text("int foo() { return 7; }")
    subprocess.run(["git", "-C", str(project), "add", "."], check=True)
    selection = single(project)
    fixture = tmp_path / "fixture"
    fixture.mkdir()
    (fixture / "target.txt").write_text("broken")
    (fixture / "check.py").write_text(
        "from pathlib import Path\nimport sys\n"
        "ok = Path('target.txt').read_text() == 'correct'\n"
        "Path(sys.argv[1]).write_text('<testsuite tests=\"1\"><testcase name=\"gold\">'"
        "+ ('' if ok else '<failure/>') + '</testcase></testsuite>')\n"
        "sys.exit(0 if ok else 1)\n")
    file = tmp_path / "cases.json"
    file.write_text(json.dumps([{"id":"one","query":"Correct the target","fixture":"fixture",
        "files":["target.txt","check.py"],"target":"target.txt",
        "verification":{"test":[sys.executable,"check.py","{junit}"],"timeout_seconds":10}}]))
    cases, directory = load_cases(file)
    cfg = SimpleNamespace(server=SimpleNamespace(gateway="http://gateway.example.test/v1",
        intelligence=True, model="coding"), agent=SimpleNamespace(context=65536,output=8192),
        intelligence=SimpleNamespace(learning=True,public_research=False,lifecycle=SimpleNamespace(enabled=False,research=None)))
    token = "mh-session-" + "x"*43
    requests = []
    def handler(req):
        if req.url.path.endswith("/session"):
            if req.method == "POST":
                return httpx.Response(200, json={"api_key":token})
            assert req.method == "DELETE"
            return httpx.Response(204)
        assert req.url.path == "/v1/chat/completions"
        scoped = req.headers["authorization"] == "Bearer " + token
        requests.append((scoped, json.loads(req.content)))
        return httpx.Response(200, headers={"X-Harness-Context":"enriched" if scoped else "unscoped"},
            json={"choices":[{"finish_reason":"stop","message":{"content":json.dumps({"content":"correct" if scoped else "wrong"})}}]})
    def fixture_verifier(cfg, config_path, scratch, spec):
        # Synthetic unit/integration fixture: real JUnit invocation in disposable
        # directory, not a claim that nono is installed on this CI machine.
        assert scratch.cwd != project and scratch.cwd != fixture
        result = verify_inside(spec, scratch.cwd)
        return {"verified": result["passed"], "execution":result}
    result = compare(cfg, None, selection, tmp_path/"cache", cases, directory,
        repetitions=2, idle_confirmed=True, transport=httpx.MockTransport(handler),
        run_verify=fixture_verifier, folder=tmp_path/"reports")
    assert result["inputs_unchanged"]
    assert result["summary"]["baseline"]["verified"] == 0
    assert result["summary"]["harness"]["verified"] == 2
    assert [s for s,_ in requests] == [False, True, True, False]
    assert all(body == requests[0][1] for _,body in requests)
    assert all(row["tests"] == 1 for row in result["samples"])
    assert (fixture/"target.txt").read_text() == "broken"
    assert (project/"reference.cpp").read_text() == "int foo() { return 7; }"
    with pytest.raises(ValueError):
        compare(cfg,None,selection,tmp_path/"cache",[],directory,idle_confirmed=True)
