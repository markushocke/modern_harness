import json
from types import SimpleNamespace
import httpx
import pytest

from modern_harness import research_qualification as q
from modern_harness.lifecycle_config import LiveResearch
from modern_harness.research_benchmark import score_report


def test_qualification_checks_actual_synthetic_vision_and_usage(tmp_path, monkeypatch):
    cfg = SimpleNamespace(server=SimpleNamespace(intelligence=True, model="coding", gateway="http://gateway/v1"),
                          agent=SimpleNamespace(output=8192), intelligence=SimpleNamespace(lifecycle=None))
    policy = LiveResearch(allow_model_query_disclosure=True, deep={"model_aliases": ["coding"], "visual": {"model_alias": "vision"}})
    monkeypatch.setattr(q, "selected_live_policy", lambda *args: policy)
    monkeypatch.setattr(q, "load_key", lambda name: None)
    monkeypatch.setenv("HARNESS_API_KEY", "test-local-key")
    calls = []
    def respond(request):
        body = json.loads(request.content)
        calls.append(body)
        vision = body["model"] == "vision"
        if vision:
            assert body["messages"][0]["content"][1]["image_url"]["url"].startswith("data:image/jpeg;base64,")
        answer = ("red,blue" if len(calls) == 3 else "blue,red") if vision else "127"
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {"content": answer}}],
            "usage": {"completion_tokens_details": {"reasoning_tokens": 15 if body["reasoning_effort"] == "high" else 3}}})
    with pytest.raises(ValueError):
        q.qualify(cfg, None, transport=httpx.MockTransport(respond), folder=tmp_path)
    result = q.qualify(cfg, None, idle_confirmed=True, transport=httpx.MockTransport(respond), folder=tmp_path)
    assert result["text_route_answered"] and result["vision_route_answered"]
    assert result["higher_reasoning_usage_observed"]
    assert len(calls) == 4


def test_scoring_never_omits_incomplete_pairs(tmp_path):
    path = tmp_path / "report.json"
    baseline = {"case": "one", "repetition": 1, "variant": "scoped_baseline", "status": "complete", "human_scores": [1, 0]}
    deep = {**baseline, "variant": "deep", "human_scores": [2, None]}
    report = {"rubrics": {"one": ["Criterion 1", "Criterion 2"]}, "samples": [baseline, deep]}
    path.write_text(json.dumps(report))
    assert score_report(path)["paired_delta"] is None
    deep["human_scores"] = [2, 1]
    path.write_text(json.dumps(report))
    result = score_report(path)
    assert result["complete"] and result["paired_delta"] == 0.5
    deep["status"] = "incomplete"
    path.write_text(json.dumps(report))
    assert not score_report(path)["complete"]
