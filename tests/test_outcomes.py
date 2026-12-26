from datetime import datetime, timezone
from contextlib import closing
import json
from pathlib import Path
from uuid import uuid4

import httpx
import pytest

from modern_harness import outcomes
from modern_harness.worker_config import WorkerConfig
from modern_harness.workspaces import single
from modern_harness.model_benchmark import compare, Case

RID = str(uuid4())
OTHER = str(uuid4())


def report(**updates):
    return outcomes.Outcome(session_id=uuid4(), primary=RID, repositories=(RID,),
        completed_at=datetime.now(timezone.utc), state="completed", exit_code=0,
        changed_sources=2, removed_sources=0, verification="not_run", **updates)


def test_outcome_auth_scope_immutability(tmp_path, monkeypatch):
    from modern_harness import service
    from fastapi.testclient import TestClient
    from modern_harness.memory import memory_db
    from modern_harness.learning import table
    monkeypatch.setenv("MEMORY_DB", str(tmp_path / "memory.db"))
    monkeypatch.setenv("HARNESS_REVIEW_KEY", "synthetic-independent-review-key")
    with memory_db() as db:
        table(db)
        db.execute("INSERT INTO lessons(repository_id,collection,record,status,created_at) VALUES (?,?,?,?,?)",
                   (RID, "test-collection", "{}", "approved", "test"))
    item = report(gateway=outcomes.GatewayAudit(decisions={"enriched": 2, "cached": 1}, injected_items=3,
                 lesson_references=[{"repository_id": RID, "lesson_id": 1}]))
    body = item.model_dump(mode="json")
    auth = {"Authorization": "Bearer " + service.key}
    review = {**auth, "X-Harness-Review-Key": "synthetic-independent-review-key"}
    with closing(TestClient(service.app)) as http:
        assert http.get("/intelligence/outcomes").status_code == 401
        assert http.post("/intelligence/outcomes", headers=auth, json=body).status_code == 403
        assert http.post("/intelligence/outcomes", headers=review, json=body).json()["duplicate"] is False
        assert http.post("/intelligence/outcomes", headers=review, json=body).json()["duplicate"] is True
        assert http.post("/intelligence/outcomes", headers=review, json={**body, "changed_sources": 3}).status_code == 409
        assert http.post("/intelligence/outcomes", headers=review, json={**body, "session_id": str(uuid4()),
                         "primary": OTHER, "repositories": [OTHER]}).status_code == 422
        unknown = {**body, "session_id": str(uuid4()), "gateway": {**body["gateway"],
                   "lesson_references": [{"repository_id": RID, "lesson_id": 999}]}}
        assert http.post("/intelligence/outcomes", headers=review, json=unknown).status_code == 409
        result = http.get("/intelligence/outcomes", headers=auth, params={"repository_id": RID}).json()
        assert result["total"] == 1
        assert result["recent_summary"]["enriched_requests"] == 2
        assert result["recent_summary"]["distinct_injected_lessons"] == 1
        assert http.get("/intelligence/outcomes", headers=auth, params={"repository_id": OTHER}).json()["total"] == 0


def test_only_verified_unchanged_primary_snapshot_is_linked():
    data = {"id": uuid4().hex, "workspace": "repo", "completed_at": datetime.now(timezone.utc).isoformat(),
            "state": "completed", "exit_code": 0, "stages": {"verification": {"status": "ok",
            "result": {"verified": True, "reports": [{"repository": "repo", "snapshot": "a"*64,
                 "spec_sha256": "b"*64, "inputs_unchanged": True, "junit": {"tests": 3, "junit_sha256": "c"*64}}]}},
            "learning": {"result": {"stored": [{"repository": "repo", "id": 2}]}},
            "detect_changes": {"result": {"repo": {"changed": 2, "removed": 1}}}}}
    good = outcomes.from_lifecycle(data, {"repo": RID}, final_snapshot="a"*64)
    assert good.verification == "passed" and good.test_evidence[0].tests == 3
    assert good.candidates[0].lesson_id == 2
    stale = outcomes.from_lifecycle(data, {"repo": RID}, final_snapshot="d"*64)
    assert stale.verification == "changed" and not stale.test_evidence
    data["stages"]["verification"]["result"]["verified"] = False
    assert outcomes.from_lifecycle(data, {"repo": RID}, final_snapshot="a"*64).verification == "failed"
    data["stages"].pop("verification")
    assert outcomes.from_lifecycle(data, {"repo": RID}, final_snapshot="a"*64).verification == "not_run"


def test_paired_model_benchmark_same_request_no_raw_text(tmp_path, monkeypatch):
    import subprocess
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    selection = single(tmp_path)
    cfg = WorkerConfig.model_validate({"server": {"host": "gateway.example.internal", "intelligence": True}, "agent": {}})
    monkeypatch.setenv("HARNESS_API_KEY", "synthetic-regular-key")
    monkeypatch.setenv("HARNESS_GATEWAY_ADMIN_KEY", "synthetic-admin-key")
    token = "mh-session-" + "a"*43
    calls = []
    def handler(req):
        if req.url.path.endswith("/session") and req.method == "POST":
            return httpx.Response(200, json={"api_key": token})
        if req.method == "DELETE":
            return httpx.Response(204)
        assert req.url.path.endswith("/chat/completions")
        scoped = req.headers["authorization"] == "Bearer " + token
        body = json.loads(req.content)
        calls.append((scoped, body))
        return httpx.Response(200, headers={"X-Harness-Context": "enriched" if scoped else "unscoped",
            "X-Harness-Context-Items": "1" if scoped else "0"}, json={"choices": [{"finish_reason": "stop",
            "message": {"content": "expected" if scoped else "wrong"}}]})
    case = Case(id="case1", query="private example query", expected="expected")
    result = compare(cfg, selection, tmp_path / "cache", [case], idle_confirmed=True, repetitions=2,
                     transport=httpx.MockTransport(handler), folder=tmp_path / "reports")
    assert [flag for flag, _ in calls] == [False, True, True, False]
    assert all(body == calls[0][1] for _, body in calls)
    assert result["summary"]["baseline"]["correct"] == 0
    assert result["summary"]["harness"]["correct"] == 2
    assert "private example query" not in Path(result["report_file"]).read_text()
    assert '"expected"' not in Path(result["report_file"]).read_text()
