"""Contract coverage: actual fresh local captures, mocked local vision/broker."""
import json
from pathlib import Path
import sys
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from modern_harness.artifact_review import NOTICE, CRITIC
from modern_harness.intelligence_gateway import SESSION_PATH
from modern_harness.research_analysis import ResearchExport
from modern_harness.visual_capture import VisualCaptureSpec, capture, final_review, local_review
from test_deep_research import deep_config
from test_live_research import KEY, ADMIN, token, prompt, auth, scope
from test_research_media import MediaProviders, QUERY, URLS, PAGES, normalized, png


class ReviewProviders(MediaProviders):
    def __init__(self):
        super().__init__()
        self.plan["review_artifact"] = True
        self.review_calls = []
        self.feedback = "revise"
        self.refine_url = "https://reference.example.edu/new.jpg"
        self.refine_page = "https://reference.example.edu/new"
        self.images[self.refine_url] = normalized(png("blue"), self.refine_url)

    async def broker(self, request):
        body = json.loads(request.content)
        if request.url.path == "/search-images" and body["query"] == QUERY + " reference views":
            self.broker_calls.append((request.url.path, body))
            return httpx.Response(200, json={"results": [
                {"url": self.refine_page, "image_url": self.refine_url},
                {"url": PAGES[1], "image_url": URLS[1]}]})
        return await super().broker(request)

    async def model(self, request):
        body = json.loads(request.content)
        notice = body["messages"][0]["content"]
        if notice not in (NOTICE, CRITIC):
            return await super().model(request)
        self.review_calls.append(body)
        assert body["model"] == "coding-dense" and body["reasoning_effort"] == "high"
        images = [item["image_url"]["url"] for item in body["messages"][1]["content"] if item["type"] == "image_url"]
        assert len(images) == 3 and all(x.startswith("data:image/jpeg;base64,") for x in images)
        feedback = self.feedback
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {"content": json.dumps({
            "verdict": feedback, "observations": ["Private rendered geometry comparison"],
            "corrections": ["Adjust the silhouette using the measured body segments."] if feedback == "revise" else [],
            "evidence": ["A1", "R1", "R2"]})}}], "usage": {"completion_tokens_details": {"reasoning_tokens": 25}}})


def settings(rounds=3):
    cfg = deep_config(pdf_documents=True, visual={"model_alias": "coding-dense",
        "review_artifacts": True, "max_review_rounds": rounds})
    cfg["max_attempts_per_session"] = 5
    return cfg


def captured_spec(root):
    # Real rendering process in a fresh output directory, no model fixture
    # supplies the screenshot. In deployment the same adapter runs in nono.
    (root / "artifact.txt").write_text("blue")
    script = ("from PIL import Image; from pathlib import Path; import os,sys; "
              "assert 'HARNESS_API_KEY' not in os.environ and 'HARNESS_MODEL_KEY' not in os.environ; "
              "Image.new('RGB',(320,240),Path('artifact.txt').read_text()).save(Path(sys.argv[1])/'view.png')")
    return VisualCaptureSpec(render=[sys.executable, "-c", script, "{output}"],
                             inputs=["artifact.txt"], views=["view.png"])


def test_closed_loop_fresh_capture_revision_and_host_gate(tmp_path, monkeypatch):
    monkeypatch.setenv("HARNESS_API_KEY", "private-credential")
    monkeypatch.setenv("HARNESS_MODEL_KEY", "private-model-credential")
    p = ReviewProviders()
    spec = captured_spec(tmp_path)
    with TestClient(p.app(**settings(rounds=2))) as client:
        scoped = token(client, public_research=True, live_research=True, artifact_review=True)
        endpoint = SESSION_PATH + "/artifact-review"
        assert client.get(endpoint, headers=auth(KEY)).status_code == 403
        assert client.get(endpoint, headers=auth(scoped)).json()["status"] == "not_planned"
        assert client.post("/v1/chat/completions", headers=auth(scoped),
                           json=prompt("Design a realistic walking giraffe")).status_code == 200
        assert "live_artifact_review_plan" in str(p.model_calls[-1])
        def relay(request):
            r = client.request(request.method, request.url.path, content=request.content, headers=dict(request.headers))
            return httpx.Response(r.status_code, content=r.content, headers=r.headers)
        status, tool = local_review("http://gateway/v1", scoped, tmp_path, spec,
                                    transport=httpx.MockTransport(relay))
        plan = status()
        assert plan["status"] == "pending" and plan["remaining_rounds"] == 2
        with pytest.raises(ValueError):
            tool(str(uuid4()))
        first = tool(plan["review_id"])
        assert first["status"] == "changes_requested" and first["remaining_rounds"] == 1
        assert first["results"][0]["corrections"]
        assert p.review_calls[0]["messages"][0]["content"] == NOTICE
        assert p.review_calls[1]["messages"][0]["content"] == CRITIC
        assert final_review(tmp_path, spec, client.get(SESSION_PATH + "/audit", headers=auth(scoped)).json())["verified"] is False
        (tmp_path / "artifact.txt").write_text("yellow")
        p.feedback = "matches"
        second = tool(plan["review_id"])
        assert second["status"] == "model_reviewed" and second["remaining_rounds"] == 0
        assert first["input_digest"] != second["input_digest"]
        audit = client.get(SESSION_PATH + "/audit", headers=auth(scoped)).json()
        assert audit["live_research"]["artifact_review_calls"] == 4
        assert audit["live_research"]["artifact_reasoning_reported"] == 4
        assert final_review(tmp_path, spec, audit)["verified"] is True
        assert "Private rendered geometry" not in json.dumps(audit)
        export = ResearchExport.model_validate(client.get(SESSION_PATH + "/live-documents",
            headers={**auth(ADMIN), "X-Harness-Session": scoped}).json())
        assert "Private rendered geometry" not in export.model_dump_json()
        assert "Private rendered geometry" not in str(p.broker_calls)
        assert "base64" not in str(p.broker_calls)
        with pytest.raises(ValueError, match="budget"):
            tool(plan["review_id"])
        (tmp_path / "artifact.txt").write_text("green")
        assert final_review(tmp_path, spec, audit)["status"] == "stale_capture"
        assert not list(tmp_path.glob(".harness-visual-*"))


def test_reference_gap_refines_only_existing_public_query(tmp_path):
    p = ReviewProviders()
    p.feedback = "reference_gap"
    spec = captured_spec(tmp_path)
    with TestClient(p.app(**settings())) as client:
        scoped = token(client, public_research=True, live_research=True, artifact_review=True)
        assert client.post("/v1/chat/completions", headers=auth(scoped), json=prompt()).status_code == 200
        path = SESSION_PATH + "/artifact-review"
        review_id = client.get(path, headers=auth(scoped)).json()["review_id"]
        body = {"review_id": review_id, **capture(tmp_path, spec)}
        resp = client.post(path, headers=auth(scoped), json=body)
        assert resp.status_code == 200, resp.text
        result = resp.json()
        assert result["status"] == "incomplete" and result["results"][0]["reference_refined"]
        assert ("/search-images", {"query": QUERY + " reference views"}) in p.broker_calls
        assert "Private rendered geometry" not in str(p.broker_calls)
        p.feedback = "matches"
        assert client.post(path, headers=auth(scoped), json=body).json()["status"] == "model_reviewed"
        # Additional generic MCP research cannot replace the original task plan.
        client.post(SESSION_PATH + "/live-research", headers=auth(scoped), json={"question": "public alternative"})
        assert client.get(path, headers=auth(scoped)).json()["review_id"] == review_id


def test_capture_rejects_symlink_and_stale_or_failed_render(tmp_path):
    spec = captured_spec(tmp_path)
    (tmp_path / "artifact.txt").unlink()
    (tmp_path / "external.txt").write_text("blue")
    (tmp_path / "artifact.txt").symlink_to(tmp_path / "external.txt")
    with pytest.raises(OSError):
        capture(tmp_path, spec)
    (tmp_path / "artifact.txt").unlink()
    (tmp_path / "artifact.txt").write_text("blue")
    (tmp_path / "view.png").write_bytes(png())
    empty = spec.model_copy(update={"render": [sys.executable, "-c", "pass", "{output}"]})
    with pytest.raises(OSError):
        capture(tmp_path, empty)
    failed = spec.model_copy(update={"render": [sys.executable, "-c", "raise SystemExit(4)", "{output}"]})
    with pytest.raises(ValueError, match="renderer"):
        capture(tmp_path, failed)


def test_artifact_review_requires_explicit_scope_and_policy(tmp_path):
    p = ReviewProviders()
    cfg = settings()
    cfg["deep"]["visual"]["review_artifacts"] = False
    with TestClient(p.app(**cfg)) as client:
        assert client.post(SESSION_PATH, headers=auth(ADMIN),
            json=scope(public_research=True, live_research=True, artifact_review=True)).status_code == 409
        scoped = token(client, public_research=True, live_research=True)
        assert client.get(SESSION_PATH + "/artifact-review", headers=auth(scoped)).status_code == 403


def test_lifecycle_rejects_stale_review_after_worker_exit(tmp_path, monkeypatch):
    from modern_harness import lifecycle
    from modern_harness.visual_capture import input_digest
    from test_lifecycle import checkout
    from modern_harness.worker_config import WorkerConfig
    selection = checkout(tmp_path)
    spec = captured_spec(selection.cwd)
    cfg = WorkerConfig.model_validate({
        "server": {"host": "nas.example.internal", "intelligence": True}, "agent": {},
        "intelligence": {"lifecycle": {"enabled": True, "learn_on_exit": False, "projects": [
            {"root": str(selection.cwd), "visual_capture": spec.model_dump()}],
            "research": {"live": {"allow_model_query_disclosure": True, **settings()}}}}})
    cache = tmp_path / "cache"
    cache.mkdir()
    monkeypatch.setattr(lifecycle, "managed_cache", lambda: cache)
    monkeypatch.setattr(lifecycle, "state_dir", lambda: tmp_path / "state")
    monkeypatch.setattr(lifecycle, "validate_launch", lambda *a, **k: None)
    monkeypatch.setattr("modern_harness.lifecycle_research.refresh", lambda *a, **k: {})
    def launch(cfg, path, selected, **kw):
        if not kw.get("refresh_only"):
            kw["audit_callback"]({"artifact_review": {"id": str(uuid4()), "status": "model_reviewed",
                "round": 1, "domains": 1, "input_digest": input_digest(selected.cwd, spec),
                "view_digests": ["a"*64], "reference_digests": ["b"*64, "c"*64]}})
            # An untracked artifact is explicitly enrolled and still caught.
            (selected.cwd / "artifact.txt").write_text("red")
        return 0
    monkeypatch.setattr(lifecycle, "launch", launch)
    reports = tmp_path / "reports"
    assert lifecycle.run_locked(cfg, tmp_path / "worker.toml", selection, reports) == 1
    result = lifecycle.latest_report(selection, reports)
    assert result["stages"]["visual_review"]["result"]["status"] == "stale_capture"
    assert result["outcome"]["visual_gate"] == "stale_capture"
    assert result["outcome"]["verification"] == "not_run"


def test_unplanned_changed_artifact_is_not_accepted(tmp_path):
    from modern_harness.visual_capture import input_digest
    spec = captured_spec(tmp_path)
    before = input_digest(tmp_path, spec)
    assert final_review(tmp_path, spec, {}, initial_digest=before)["status"] == "not_planned"
    (tmp_path / "artifact.txt").write_text("red")
    assert final_review(tmp_path, spec, {}, initial_digest=before)["status"] == "review_missing"


def test_worker_exposes_only_fixed_visual_review_tools():
    import asyncio
    from modern_harness.worker_mcp import build_mcp
    mcp = build_mcp(object(), visual_review=(lambda: {"status": "pending"}, lambda rid: {"review_id": rid}))
    names = {t.name for t in asyncio.run(mcp.list_tools())}
    assert {"visual_review_status", "review_visual_result"} <= names
    normal = {t.name for t in asyncio.run(build_mcp(object()).list_tools())}
    assert not {"visual_review_status", "review_visual_result"} & normal
    # Tool schema accepts just one review ID, not arbitrary shell or paths.
    tool = next(t for t in asyncio.run(mcp.list_tools()) if t.name == "review_visual_result")
    assert set(tool.inputSchema["properties"]) == {"review_id"}
