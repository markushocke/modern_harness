from contextlib import contextmanager
import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from modern_harness import research_benchmark as benchmark
from modern_harness.lifecycle_config import LiveResearch


def test_paired_research_benchmark_uses_fresh_sessions_and_human_scoring(monkeypatch, tmp_path):
    cases = benchmark.load_cases(Path(__file__).parent.parent / "config/deep-research-benchmark.json")[:2]
    cfg = SimpleNamespace(server=SimpleNamespace(intelligence=True, model="coding", gateway="http://gateway/v1"),
                          agent=SimpleNamespace(output=8192), intelligence=SimpleNamespace(lifecycle=None))
    policy = LiveResearch(allow_model_query_disclosure=True, deep={"model_aliases": ["coding"]})
    monkeypatch.setattr(benchmark, "selected_live_policy", lambda *args: policy)
    monkeypatch.setattr(benchmark, "load_key", lambda name: None)
    sessions, requests = [], []
    @contextmanager
    def session(*args, live_probe, **kwargs):
        sessions.append(live_probe)
        yield "deep" if live_probe else "baseline"
    monkeypatch.setattr(benchmark, "model_session", session)
    def respond(request):
        from modern_harness.gateway_timeouts import live_response_timeout_seconds
        assert request.extensions["timeout"]["read"] == live_response_timeout_seconds(policy.timeout_seconds)
        deep = request.headers["authorization"] == "Bearer deep"
        if request.url.path.endswith("/audit"):
            return httpx.Response(200, json={"live_research": {"deep_model_calls": 5, "deep_reviewed": 1} if deep else {}})
        body = json.loads(request.content)
        requests.append(body)
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {"content": "answer to evaluate"}}]})
    with pytest.raises(ValueError, match="public tasks"):
        benchmark.compare(cfg, None, tmp_path, cases, idle_confirmed=True)
    result = benchmark.compare(cfg, None, tmp_path, cases, idle_confirmed=True,
        public_confirmed=True, transport=httpx.MockTransport(respond), folder=tmp_path)
    assert sessions == [False, True, True, False]
    assert requests[0] == requests[1] and requests[2] == requests[3]
    assert all(r["reasoning_effort"] == "high" for r in requests)
    assert result["quality"] == "human_review_required"
    report = Path(result["report_file"])
    assert report.stat().st_mode & 0o777 == 0o600
    payload = json.loads(report.read_text())
    assert all(all(score is None for score in row["human_scores"]) for row in payload["samples"])
    assert "answer to evaluate" not in str(result)
