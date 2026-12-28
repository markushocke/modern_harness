"""Comparative research, provenance, permission and reuse through real seams."""
from datetime import datetime, timezone
import json
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from modern_harness.contracts import PUBLIC_RESEARCH_ID, PublicProvenance, SourceMetadata
from modern_harness.indexer import chunks
from modern_harness.knowledge import Knowledge
from modern_harness.learning import approved, get, propose, review
from modern_harness.lifecycle_config import ResearchSource
from modern_harness.lifecycle_research import retain_live_documents
from modern_harness.research_analysis import ANALYSIS_NOTICE, ResearchExport, pick_fragment
from modern_harness.learning_contracts import Candidate
from modern_harness.outcomes import GatewayAudit, Outcome, record
from test_live_research import Providers, doc, URL, SECOND, KEY, ADMIN, RID, auth, token, prompt, PRIVATE_TEXT
from modern_harness.intelligence_gateway import SESSION_PATH

THIRD = "https://third.example.org/ref"
CLAIM = "Cooperative cancellation depends on explicit stop checks."


class ComparisonProviders(Providers):
    def __init__(self):
        super().__init__()
        self.docs[SECOND] = doc(SECOND, text="Some operations do not stop until completion.")
        self.docs[THIRD] = doc(THIRD, text="Stop checks are required to cooperate with cancellation.")
        self.analyses = []
        self.followup = "C++ stop token checks cooperative cancellation"
        self.bad_id = False
        self.fail_final = False

    async def model(self, request):
        body = json.loads(request.content)
        if body["messages"][0]["content"] != ANALYSIS_NOTICE:
            return await super().model(request)
        self.model_calls.append(body)
        supplied = json.loads(body["messages"][1]["content"])
        self.analyses.append(supplied)
        assert PRIVATE_TEXT not in str(supplied) and "PrivateCheckout" not in str(supplied)
        ids = [row["id"] for row in supplied["sources"]]
        if self.fail_final and len(self.analyses) == 2:
            return httpx.Response(502)
        claim = {"claim": CLAIM, "supports": ["s6" if self.bad_id else ids[0]],
                 "contradicts": [ids[1]] if len(ids) > 1 else []}
        if len(ids) > 2:
            claim["supports"].append(ids[2])
        plan = {"claims": [claim], "followup_query": self.followup if len(self.analyses) == 1 else None}
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop",
            "message": {"content": json.dumps(plan)}}]})

    async def broker(self, request):
        if request.url.path == "/search" and json.loads(request.content)["query"] == self.followup:
            self.results = [{"url": THIRD}, {"url": URL}]
        return await super().broker(request)


def test_same_turn_comparison_followup_shared_budget_and_admin_export():
    p = ComparisonProviders()
    with TestClient(p.app(analysis={}, max_attempts_per_session=2)) as client:
        scoped = token(client, public_research=True, live_research=True)
        result = client.post("/v1/chat/completions", headers=auth(scoped), json=prompt())
        assert result.status_code == 200
        final = str(p.model_calls[-1])
        assert all(url in final for url in (URL, SECOND, THIRD))
        assert "live_public_assessment" in final and "Unreviewed model assessment" in final
        assert CLAIM in final and "conflicted" in final
        data = client.get(SESSION_PATH + "/live-documents", headers={**auth(ADMIN), "X-Harness-Session": scoped}).json()
        export = ResearchExport.model_validate(data)
        assert len(export.documents) == 3 and len(export.findings) == 1
        assert export.findings[0].assessment() == "conflicted"
        assert {e.relation for e in export.findings[0].evidence} == {"supports", "contradicts"}
        counts = GatewayAudit.model_validate(client.get(SESSION_PATH + "/audit", headers=auth(scoped)).json()).live_research
        assert counts["searches"] == 2 and counts["followup_searches"] == 1 and counts["conflicted"] == 1
        assert counts["analysis_attempts"] == 2
        before = list(p.broker_calls)
        assert client.post(SESSION_PATH + "/live-research", headers=auth(scoped),
                           json={"question": "Next question"}).json()["references"] == []
        assert client.post("/v1/chat/completions", headers=auth(scoped), json=prompt()).status_code == 200
        assert p.broker_calls == before


@pytest.mark.parametrize("reason", ["unknown_id", "failed_final", "private_followup", "budget", "duplicate_query"])
def test_failed_or_disallowed_analysis_still_delivers_primary_evidence(reason):
    p = ComparisonProviders()
    policy = {"analysis": {}, "max_attempts_per_session": 2, "private_terms": ["PrivateCheckout"]}
    if reason == "unknown_id":
        p.bad_id = True
    elif reason == "failed_final":
        p.fail_final = True
    elif reason == "private_followup":
        p.followup = "PrivateCheckout cancellation"
    elif reason == "budget":
        policy["max_attempts_per_session"] = 1
    else:
        p.followup = p.plan["query"]
    with TestClient(p.app(**policy)) as client:
        scoped = token(client, public_research=True, live_research=True)
        data = client.post(SESSION_PATH + "/live-research", headers=auth(scoped),
                           json={"question": "C++ cooperative cancellation"}).json()
        assert any(r["kind"] == "live_public_reference" for r in data["references"])
        export = client.get(SESSION_PATH + "/live-documents",
                            headers={**auth(ADMIN), "X-Harness-Session": scoped}).json()
        assert bool(export["findings"]) == (reason not in ("unknown_id", "failed_final"))
        assert len([c for c in p.broker_calls if c[0] == "/search"]) == (2 if reason == "failed_final" else 1)
        assert "PrivateCheckout" not in str(p.broker_calls)


def finding(documents, *, conflicting=False):
    evidence = []
    for i, d in enumerate(documents):
        fragment = pick_fragment(d, {"cancellation"})
        evidence.append(fragment.evidence.model_copy(update={"relation": "contradicts" if conflicting and i else "supports"}))
    return Candidate(repository_id=PUBLIC_RESEARCH_ID, kind="fact", claim=CLAIM, model="coding", evidence=evidence)


def test_exact_chunk_binding_and_duplicate_content_not_independence():
    one = doc(text="Unrelated\n" * 85 + "Cancellation stop checks\n")
    two = doc(SECOND, text=one.text)
    result = finding([one, two])
    assert result.assessment() == "single_source"
    assert result.evidence[0].line > 1
    assert ResearchExport(documents=[one, two], findings=[result]).findings
    raw = result.model_dump()
    raw["evidence"][0]["offset"] += 1
    with pytest.raises(ValueError, match="exported fragments"):
        ResearchExport(documents=[one, two], findings=[Candidate.model_validate(raw)])
    with pytest.raises(ValueError):
        Candidate.model_validate({**result.model_dump(), "repository_id": RID})


@pytest.mark.parametrize("allow_second,fail_second", [(False, False), (True, True), (True, False)])
def test_retention_requires_all_supporting_and_opposing_sources(monkeypatch, allow_second, fail_second):
    monkeypatch.setenv("HARNESS_API_KEY", KEY)
    docs = [doc(), doc(SECOND, text="Another source contradicts the claim.")]
    export = ResearchExport(documents=docs, findings=[finding(docs, conflicting=True)])
    policies = [ResearchSource(url=URL, license="Reviewed storage")]
    if allow_second:
        policies.append(ResearchSource(url=SECOND, license="Reviewed storage"))
    calls = []
    def handler(req):
        assert req.headers["authorization"] == "Bearer " + KEY
        data = json.loads(req.content)
        calls.append((req.url.path, data))
        if req.url.path == "/knowledge/source":
            return httpx.Response(502 if data["source"] == SECOND and fail_second else 200, json={"count": 1})
        assert req.url.path == "/learning/candidates"
        assert {e["relation"] for e in data["evidence"]} == {"supports", "contradicts"}
        assert "status" not in data and data["repository_id"] == PUBLIC_RESEARCH_ID
        return httpx.Response(200, json={"id": 7, "status": "pending"})
    retained = retain_live_documents(SimpleNamespace(server=SimpleNamespace(knowledge="http://knowledge.example.internal")),
                                     export, policies, transport=httpx.MockTransport(handler))
    allowed = allow_second and not fail_second
    assert retained.counts["retained_findings"] == int(allowed)
    assert retained.candidate_ids == ({7} if allowed else set())
    assert len([c for c in calls if c[0] == "/learning/candidates"]) == int(allowed)


def test_review_conflict_invalidation_and_public_outcome_link(tmp_path, monkeypatch):
    monkeypatch.setenv("MEMORY_DB", str(tmp_path / "memory.db"))
    monkeypatch.setenv("EMBED_DIM", "2")
    k = Knowledge(QdrantClient(":memory:"), lambda texts, query=False: [
        {"index": i, "embedding": [1., 0.], "sparse": {"indices": [1], "values": [1.]}}
        for i, _ in enumerate(texts)])
    docs = [doc(), doc(SECOND, text="Stop checks are required.")]
    def put(d):
        provenance = PublicProvenance(**d.model_dump(exclude={"text", "retrieved_at"}),
            retrieved_at=d.retrieved_at.isoformat(), license_note="Reviewed storage")
        meta = SourceMetadata(repository_id=PUBLIC_RESEARCH_ID, repository_name="Public research",
            repository_root="public-research", relative_path=d.canonical_url, digest=d.text_sha256, public_source=provenance)
        k.replace(d.canonical_url, list(chunks(d.canonical_url, d.text)), meta)
    for d in docs:
        put(d)
    contradictory = propose(k, finding(docs, conflicting=True))["id"]
    assert get(k, contradictory)["assessment"] == "conflicted"
    assert not review(k, contradictory, "approved")["transitioned"]
    assert approved(k, PUBLIC_RESEARCH_ID)["items"] == []
    good = propose(k, finding(docs))["id"]
    assert get(k, good)["assessment"] == "multiple_origins"
    assert review(k, good, "approved")["transitioned"]
    assert [row["id"] for row in approved(k, PUBLIC_RESEARCH_ID, "cancellation", ranked=True)["items"]] == [good]
    outcome = Outcome(session_id=uuid4(), primary=RID, repositories=[RID], completed_at=datetime.now(timezone.utc),
        state="completed", exit_code=0, changed_sources=0, removed_sources=0, verification="not_run",
        gateway=GatewayAudit(public_candidates=(contradictory, good),
            lesson_references=[{"repository_id": PUBLIC_RESEARCH_ID, "lesson_id": good}]))
    assert record(outcome)["session_id"] == str(outcome.session_id)
    with pytest.raises(ValueError, match="nonpublic"):
        record(outcome.model_copy(update={"session_id": uuid4(), "gateway": GatewayAudit(public_candidates=(999,))}))
    put(doc(SECOND, text="Updated text."))
    assert get(k, good)["status"] == "stale"
    assert get(k, contradictory)["status"] == "stale"
    assert approved(k, PUBLIC_RESEARCH_ID)["items"] == []


def test_host_session_exports_then_revokes_then_proposes_and_links(tmp_path, monkeypatch):
    from modern_harness.gateway_session import model_session
    from modern_harness.worker_config import WorkerConfig
    from modern_harness.workspaces import Selection, Checkout
    monkeypatch.setenv("HARNESS_API_KEY", KEY)
    monkeypatch.setenv("HARNESS_GATEWAY_ADMIN_KEY", ADMIN)
    docs = [doc(), doc(SECOND, text="Cooperative work needs explicit checks.")]
    export = ResearchExport(documents=docs, findings=[finding(docs)])
    cfg = WorkerConfig.model_validate({"server": {"host": "storage.example.internal", "intelligence": True},
        "agent": {}, "intelligence": {"learning": True, "lifecycle": {"enabled": True, "research": {
            "live": {"allow_model_query_disclosure": True, "analysis": {},
                     "retain": [{"url": d.canonical_url, "license": "Reviewed source"} for d in docs]}}}}})
    repo = tmp_path / "repo"
    repo.mkdir()
    selection = Selection("repo", (Checkout("repo", repo, "write"),))
    issued = "mh-session-" + "x" * 43
    calls = []
    def handler(req):
        calls.append((req.method, req.url.path))
        if req.url.path == SESSION_PATH and req.method == "POST":
            assert json.loads(req.content)["live_research"]
            return httpx.Response(200, json={"api_key": issued})
        if req.url.path.endswith("/live-documents"):
            assert req.headers["authorization"] == "Bearer " + ADMIN
            return httpx.Response(200, json=export.model_dump(mode="json"))
        if req.url.path.endswith("/audit"):
            return httpx.Response(200, json={"live_research": {"planned": 1, "searches": 1, "findings": 1}})
        if req.method == "DELETE":
            return httpx.Response(204)
        assert ("DELETE", SESSION_PATH) in calls
        assert req.headers["authorization"] == "Bearer " + KEY
        if req.url.path == "/knowledge/source":
            return httpx.Response(200, json={"count": 1})
        assert req.url.path == "/learning/candidates"
        assert calls.count(("PUT", "/knowledge/source")) == 2
        return httpx.Response(200, json={"id": 8, "status": "pending"})
    audits = []
    with model_session(cfg, selection, tmp_path / "cache", checkpoint_id=str(uuid4()),
                       transport=httpx.MockTransport(handler), audit_callback=audits.append):
        assert len(calls) == 1
    assert audits[0]["public_candidates"] == [8]
    assert audits[0]["live_research"]["retained_findings"] == 1


def test_conflict_correction_requires_retained_evidence_and_second_review(tmp_path, monkeypatch):
    from modern_harness.learning import resolve_conflict
    from modern_harness.learning_contracts import ResolveConflict
    monkeypatch.setenv("MEMORY_DB", str(tmp_path / "memory.db"))
    monkeypatch.setenv("EMBED_DIM", "2")
    k = Knowledge(QdrantClient(":memory:"), lambda texts, query=False: [
        {"index": i, "embedding": [1., 0.], "sparse": {"indices": [1], "values": [1.]}}
        for i, _ in enumerate(texts)])
    docs = [doc(), doc(SECOND, text="Cancellation needs explicit stop checks.")]
    for d in docs:
        provenance = PublicProvenance(**d.model_dump(exclude={"text", "retrieved_at"}),
            retrieved_at=d.retrieved_at.isoformat(), license_note="Reviewed storage")
        meta = SourceMetadata(repository_id=PUBLIC_RESEARCH_ID, repository_name="Public research",
            repository_root="public-research", relative_path=d.canonical_url, digest=d.text_sha256, public_source=provenance)
        k.replace(d.canonical_url, list(chunks(d.canonical_url, d.text)), meta)
    previous = finding(docs, conflicting=True)
    old = propose(k, previous)["id"]
    revised = ResolveConflict(claim="Cancellation applies with explicit stop checks.",
        rationale="The opposing source qualifies the scope of the claim.",
        evidence=[previous.evidence[0], previous.evidence[1].model_copy(update={"relation": "qualifies"})])
    with pytest.raises(ValueError):
        resolve_conflict(k, old, revised.model_copy(update={"evidence": revised.evidence[:1]}))
    result = resolve_conflict(k, old, revised)
    assert result["transitioned"] and result["status"] == "pending"
    assert get(k, old)["status"] == "rejected"
    item = get(k, result["id"])
    assert item["resolution"]["previous_id"] == old
    assert item["assessment"] == "single_source"
    assert approved(k, PUBLIC_RESEARCH_ID)["items"] == []
    assert review(k, result["id"], "approved")["transitioned"]
    assert [i["id"] for i in approved(k, PUBLIC_RESEARCH_ID)["items"]] == [result["id"]]
    k.remove_source(docs[1].canonical_url, PUBLIC_RESEARCH_ID)
    assert get(k, result["id"])["status"] == "stale"
