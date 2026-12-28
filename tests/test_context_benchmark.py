from pathlib import Path
from types import SimpleNamespace
import pytest
from modern_harness.context_benchmark import Case, evaluate, load_cases
from modern_harness.worker_mcp import route_context


def test_retrieval_benchmark_reports_scope_gap(tmp_path):
    a = {"repository": "app", "repository_id": "a", "results": [
        {"relative_path": "app.cpp", "source": "/app/app.cpp", "line": 1, "text": "app"}]}
    b = {"repository": "lib", "repository_id": "b", "results": [
        {"relative_path": "lib.cpp", "source": "/lib/lib.cpp", "line": 1, "text": "lib"}]}
    class Worker:
        def selected(self):
            def get(name):
                if name not in ("app", "lib"):
                    raise ValueError("unapproved")
            return SimpleNamespace(primary="app", get=get)
        def scope(self, name):
            return "a"
        def read(self, *args, **kwargs):
            return a["results"]
        def task_context(self, query, max_chars):
            return route_context([a, b], "app", max_chars)
    case = Case.model_validate({"query": "example", "expected": [
        {"repository": "app", "relative_path": "app.cpp"},
        {"repository": "lib", "relative_path": "lib.cpp", "line": 1}]})
    result = evaluate(Worker(), [case], 2000)
    assert result["summary"]["primary_hybrid"]["recall"] == 0.5
    assert result["summary"]["workspace_context"]["recall"] == 1
    assert result["cases"][0]["workspace_context"]["context_chars"] <= 2000
    file = tmp_path / "cases.json"
    file.write_text("[" + case.model_dump_json() + "]")
    assert load_cases(file) == [case]
    file.write_text("[]")
    with pytest.raises(ValueError):
        load_cases(file)
