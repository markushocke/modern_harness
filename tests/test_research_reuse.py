"""Public-only per-domain retrieval and durable advisory report contracts."""
from datetime import datetime, timezone
import json
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from modern_harness.contracts import PUBLIC_RESEARCH_ID, PublicProvenance, SourceMetadata
from modern_harness.intelligence_gateway import SESSION_PATH
from modern_harness.indexer import chunks
from modern_harness.knowledge import Knowledge
from modern_harness.learning import propose, get
from modern_harness.learning_contracts import Candidate
from modern_harness.lifecycle_config import ResearchSource
from modern_harness.lifecycle_research import retain_live_documents
from modern_harness.outcomes import GatewayAudit, Outcome, record, inventory
from modern_harness.research_analysis import ResearchExport
from test_deep_research import DeepProviders, deep_config, ANATOMY, ANIMATION, A, B, C, D, E
from test_live_research import ADMIN, KEY, RID, auth, token, prompt, doc, PRIVATE_TEXT


def provenance(document):
    return PublicProvenance(**document.model_dump(exclude={"text", "retrieved_at"}),
        retrieved_at=document.retrieved_at.isoformat(), license_note="Operator reviewed")


def row(document):
    return {"repository_id": PUBLIC_RESEARCH_ID, "source": document.canonical_url,
            "digest": document.text_sha256, "line": 1, "offset": 0, "text": document.text,
            "public_source": provenance(document).model_dump()}


class IndexedProviders(DeepProviders):
    def __init__(self):
        super().__init__()
        self.lookups = []
        self.rows = {ANATOMY: [row(self.docs[A]), row(self.docs[B])],
                     ANIMATION: [row(self.docs[C]), row(self.docs[D]), row(self.docs[E])]}
        self.bad_scope = False

    async def knowledge(self, request):
        body = json.loads(request.content)
        if request.url.path == "/knowledge/context-search" and body["repository_ids"] == [PUBLIC_RESEARCH_ID]:
            self.lookups.append(body["query"])
            rows = self.rows.get(body["query"], [])
            if self.bad_scope:
                rows = [{"repository_id": RID, "text": PRIVATE_TEXT}]
            return httpx.Response(200, json={"groups": [{"repository_id": PUBLIC_RESEARCH_ID, "results": rows}]})
        return await super().knowledge(request)


def test_reuse_complete_without_broker_and_report_roundtrip(tmp_path, monkeypatch):
    p = IndexedProviders()
    with TestClient(p.app(**deep_config(record_reports=True))) as client:
        scoped = token(client, public_research=True, live_research=True)
        request = prompt("Create a realistic walking giraffe")
        assert client.post("/v1/chat/completions", headers=auth(scoped), json=request).status_code == 200
        assert p.lookups == [ANATOMY, ANIMATION]
        assert p.broker_calls == []
        audit = GatewayAudit.model_validate(client.get(SESSION_PATH + "/audit", headers=auth(scoped)).json())
        assert audit.live_research["deep_indexed_reviewed"] == 2
        assert audit.live_research["deep_reviewed"] == 1
        report, = audit.deep_reports
        assert report.status == "reviewed" and report.web_searches == 0 and report.indexed_queries == 2
        assert report.criteria and len(report.topics) == 2
        serialized = report.model_dump_json()
        assert "Create a realistic walking giraffe" not in serialized and PRIVATE_TEXT not in serialized
        assert p.docs[A].text not in serialized
        export = ResearchExport.model_validate(client.get(SESSION_PATH + "/live-documents",
            headers={**auth(ADMIN), "X-Harness-Session": scoped}).json())
        assert not export.documents and len(export.findings) == 2 and len(export.indexed_evidence) == 4
        # Exact identity references must not be fabricated or omitted.
        with pytest.raises(ValueError, match="bind"):
            ResearchExport(documents=[], findings=export.findings)
    monkeypatch.setenv("MEMORY_DB", str(tmp_path / "outcomes.db"))
    outcome = Outcome(session_id=uuid4(), primary=RID, repositories=[RID], completed_at=datetime.now(timezone.utc),
        state="completed", exit_code=0, changed_sources=0, removed_sources=0, verification="not_run", gateway=audit)
    assert record(outcome)["duplicate"] is False
    saved = inventory(RID)["items"][0]["gateway"]["deep_reports"][0]
    assert saved == report.model_dump(mode="json")


def test_gaps_trigger_web_after_indexed_lookup():
    p = IndexedProviders()
    p.rows[ANIMATION] = [row(p.docs[C])] # single origin is not enough
    with TestClient(p.app(**deep_config())) as client:
        scoped = token(client, public_research=True, live_research=True)
        assert client.post("/v1/chat/completions", headers=auth(scoped), json=prompt()).status_code == 200
        assert p.lookups == [ANATOMY, ANIMATION]
        queries = [item["query"] for path, item in p.broker_calls if path == "/search"]
        assert queries == [ANIMATION, "giraffe gait variability stride evidence"]
        audit = GatewayAudit.model_validate(client.get(SESSION_PATH + "/audit", headers=auth(scoped)).json())
        assert audit.live_research["deep_indexed_reviewed"] == 1
        assert not audit.deep_reports  # durable model-derived text is opt-in


def test_bad_public_scope_cannot_be_used():
    p = IndexedProviders()
    p.bad_scope = True
    with TestClient(p.app(**deep_config())) as client:
        scoped = token(client, public_research=True, live_research=True)
        assert client.post("/v1/chat/completions", headers=auth(scoped), json=prompt()).status_code == 200
        audit = GatewayAudit.model_validate(client.get(SESSION_PATH + "/audit", headers=auth(scoped)).json())
        assert audit.live_research["deep_indexed_failures"] == 2
        assert all(PRIVATE_TEXT not in str(body) for body in p.critics)


def test_mixed_stored_evidence_rechecked_before_candidate_persistence(tmp_path, monkeypatch):
    monkeypatch.setenv("HARNESS_API_KEY", KEY)
    monkeypatch.setenv("MEMORY_DB", str(tmp_path / "memory.db"))
    monkeypatch.setenv("EMBED_DIM", "2")
    k = Knowledge(QdrantClient(":memory:"), lambda texts, query=False: [
        {"index": i, "embedding": [1., 0.], "sparse": {"indices": [1], "values": [1.]}}
        for i, _ in enumerate(texts)])
    p = IndexedProviders()
    def put(document):
        meta = SourceMetadata(repository_id=PUBLIC_RESEARCH_ID, repository_name="Public research",
            repository_root="public-research", relative_path=document.canonical_url,
            digest=document.text_sha256, public_source=provenance(document))
        k.replace(document.canonical_url, list(chunks(document.canonical_url, document.text)), meta)
    for d in (p.docs[A], p.docs[B], p.docs[C], p.docs[D], p.docs[E]):
        put(d)
    with TestClient(p.app(**deep_config())) as client:
        scoped = token(client, public_research=True, live_research=True)
        assert client.post("/v1/chat/completions", headers=auth(scoped), json=prompt()).status_code == 200
        export = ResearchExport.model_validate(client.get(SESSION_PATH + "/live-documents",
            headers={**auth(ADMIN), "X-Harness-Session": scoped}).json())
    policies = [ResearchSource(url=url, license="Operator reviewed") for url in (A, B, C, D, E)]
    attempts = []
    def handler(req):
        assert req.url.path == "/learning/candidates"  # never re-import indexed text
        candidate = Candidate.model_validate_json(req.content)
        attempts.append(candidate)
        try:
            return httpx.Response(200, json=propose(k, candidate))
        except ValueError:
            return httpx.Response(409, json={"error": "Evidence no longer current"})
    cfg = SimpleNamespace(server=SimpleNamespace(knowledge="http://knowledge.example.internal"))
    # Remove permission on B before attempting retention: the anatomy
    # claim is not saved with one side of the evidence omitted.
    restricted = retain_live_documents(cfg, export, [rule for rule in policies if rule.url != B],
                                       transport=httpx.MockTransport(handler))
    assert restricted.counts["retained_findings"] == 1
    assert len(attempts) == 1
    put(doc(B, text="Updated text no longer matches the original source generation."))
    attempts.clear()
    result = retain_live_documents(cfg, export, policies, transport=httpx.MockTransport(handler))
    assert len(attempts) == 2 and result.counts["finding_retention_failures"] == 1
    assert result.counts["retained_findings"] == 1
    assert all(get(k, n)["status"] == "pending" for n in result.candidate_ids)
