"""Deep research contract: deterministic local model and isolated broker fixtures."""
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from modern_harness.deep_research import PLAN_NOTICE, ANALYST_NOTICE, CRITIC_NOTICE, SYNTHESIS_NOTICE
from modern_harness.intelligence_gateway import SESSION_PATH
from modern_harness.lifecycle_config import LiveResearch
from modern_harness.outcomes import GatewayAudit
from modern_harness.research_analysis import ResearchExport
from test_live_research import Providers, doc, auth, token, prompt, ADMIN, PRIVATE_TEXT

ANATOMY = "giraffe skeletal proportions anatomy"
ANIMATION = "giraffe locomotion gait biomechanics"
COUNTER = "giraffe gait variability stride evidence"
A = "https://museum.example.org/anatomy"
A2 = "https://museum.example.org/repeated"
B = "https://journal.example.org/anatomy"
C = "https://wildlife.example.org/gait"
D = "https://university.example.org/gait"
E = "https://research.example.org/gait"
F = "https://another.example.org/gait"


class DeepProviders(Providers):
    def __init__(self):
        super().__init__()
        self.plan = {"topics": [{"question": "How are giraffe body proportions established?", "query": ANATOMY},
                                {"question": "How should giraffe walking motion be represented?", "query": ANIMATION}]}
        self.docs = {url: doc(url, text=text) for url, text in {
            A: "Anatomical measurements distinguish segment proportions.",
            A2: "A duplicate result from the same origin.",
            B: "Measured giraffe morphology includes body segment measurements.",
            C: "Stride measurements vary by movement speed.",
            D: "Walking gait is dependent on locomotion speed.",
            E: "Independent observations describe gait variation at different speeds.",
            F: "Joint angles vary during gait cycles.",
        }.items()}
        self.search_results = {ANATOMY: [A, A2, B], ANIMATION: [C, D], COUNTER: [E, F]}
        self.critics = []
        self.failure = None

    async def model(self, request):
        body = json.loads(request.content)
        notice = body["messages"][0]["content"]
        if notice not in (PLAN_NOTICE, ANALYST_NOTICE, CRITIC_NOTICE, SYNTHESIS_NOTICE):
            return await super().model(request)
        self.model_calls.append(body)
        assert body["reasoning_effort"] == "high"
        assert body["stream"] is False
        assert body["model"] == "coding"
        assert body["max_tokens"] == 4096
        supplied = json.loads(body["messages"][1]["content"])
        if self.failure == "unsupported_high":
            return httpx.Response(400, json={"error": "Unsupported reasoning effort"})
        if notice == PLAN_NOTICE:
            assert PRIVATE_TEXT not in str(supplied)
            response = self.plan
        elif notice == ANALYST_NOTICE:
            ids = [f["id"] for f in supplied["sources"]]
            response = {"claims": [{"claim": "Measurements are required for an accurate model.",
                        "supports": ids[:2], "contradicts": []}], "gaps": [], "followup_query": None}
        elif notice == CRITIC_NOTICE:
            self.critics.append(supplied)
            ids = [f["id"] for f in supplied["sources"]]
            followup = COUNTER if "walking" in supplied["question"] and len(ids) == 2 else None
            response = {"claims": [{"claim": "Use measured proportions or gait rather than assumptions.",
                        "supports": ["s6"] if self.failure == "unknown_source" else ids[:2], "contradicts": []}],
                        "gaps": ["Check variation in gait"] if followup else [],
                        "followup_query": followup, "sufficient": not followup}
        else:
            assert supplied["findings"]
            ids = [f["id"] for f in supplied["findings"]]
            response = {"recommendations": [{"text": "Validate proportions and walking against measurements.",
                        "findings": ids}], "gaps": [], "ready": True}
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop",
            "message": {"content": json.dumps(response)}}]})

    async def broker(self, request):
        if request.url.path == "/search":
            query = json.loads(request.content)["query"]
            self.results = [{"url": url} for url in self.search_results.get(query, [])]
        return await super().broker(request)


def deep_config(**overrides):
    return {"deep": {"model_aliases": ["coding"], "max_topics": 2, **overrides},
            "max_attempts_per_session": 3, "max_documents": 2, "timeout_seconds": 120}


def audit(client, scoped):
    return GatewayAudit.model_validate(client.get(SESSION_PATH + "/audit", headers=auth(scoped)).json()).live_research


def test_breadth_then_independent_critique_and_followup_before_agent_inference():
    p = DeepProviders()
    with TestClient(p.app(**deep_config())) as client:
        scoped = token(client, public_research=True, live_research=True)
        request = {**prompt("Create a realistic walking giraffe in Three.js"), "reasoning_effort": "low"}
        response = client.post("/v1/chat/completions", headers=auth(scoped), json=request)
        assert response.status_code == 200 and response.headers["x-harness-context"] == "enriched"
        queries = [item["query"] for path, item in p.broker_calls if path == "/search"]
        assert queries == [ANATOMY, ANIMATION, COUNTER]
        assert A2 not in [item["url"] for path, item in p.broker_calls if path == "/fetch"]
        assert len(p.critics) == 3
        assert p.model_calls[-1]["reasoning_effort"] == "low"
        assert "Model-reviewed research" in str(p.model_calls[-1])
        assert "Advisory task synthesis" in str(p.model_calls[-1])
        assert "Validate proportions and walking against measurements" in str(p.model_calls[-1])
        assert PRIVATE_TEXT not in str(p.broker_calls)
        counts = audit(client, scoped)
        assert counts["deep_topics"] == 2 and counts["deep_topic_reviewed"] == 2
        assert counts["deep_reviewed"] == 1 and counts["deep_followup_searches"] == 1
        assert counts["deep_model_calls"] == 8 and counts["deep_syntheses"] == 1
        exp = ResearchExport.model_validate(client.get(SESSION_PATH + "/live-documents",
            headers={**auth(ADMIN), "X-Harness-Session": scoped}).json())
        assert len(exp.documents) == 6 and len(exp.findings) == 2
        assert all(f.assessment() == "multiple_origins" for f in exp.findings)
        before = list(p.broker_calls)
        assert client.post("/v1/chat/completions", headers=auth(scoped), json=request).status_code == 200
        assert p.broker_calls == before


@pytest.mark.parametrize("reason", ["unsupported_high", "unknown_source", "unqualified", "private_query", "budget"])
def test_failed_or_insufficient_research_is_not_presented_as_complete(reason):
    p = DeepProviders()
    config = deep_config()
    if reason == "unqualified":
        config["deep"]["model_aliases"] = ["coding-dense"]
    elif reason == "private_query":
        p.plan["topics"][1]["query"] = "PrivateCheckout credentials"
        config["private_terms"] = ["PrivateCheckout"]
    elif reason == "budget":
        config["max_attempts_per_session"] = 2
    else:
        p.failure = reason
    with TestClient(p.app(**config)) as client:
        scoped = token(client, public_research=True, live_research=True)
        response = client.post("/v1/chat/completions", headers=auth(scoped), json=prompt())
        assert response.status_code == 200
        counts = audit(client, scoped)
        assert counts["deep_incomplete"] == 1
        assert "deep_reviewed" not in counts
        assert '"assessment": "incomplete"' in str(p.model_calls[-1]) or '"assessment":"incomplete"' in str(p.model_calls[-1])
        if reason in ("unsupported_high", "unqualified", "private_query"):
            assert not p.broker_calls
        if reason == "unqualified":
            assert counts["deep_unqualified_model"] == 1
        if reason == "budget":
            assert len([x for x in p.broker_calls if x[0] == "/search"]) == 2
        if reason == "unknown_source":
            exp = ResearchExport.model_validate(client.get(SESSION_PATH + "/live-documents",
                headers={**auth(ADMIN), "X-Harness-Session": scoped}).json())
            assert not exp.findings


def test_deep_is_explicit_and_bounded():
    with pytest.raises(ValueError):
        LiveResearch(allow_model_query_disclosure=True, timeout_seconds=120)
    with pytest.raises(ValueError):
        LiveResearch(allow_model_query_disclosure=True, deep={"model_aliases": []})
    with pytest.raises(ValueError):
        LiveResearch(allow_model_query_disclosure=True, deep={"model_aliases": ["coding"]}, analysis={})
    with pytest.raises(ValueError):
        LiveResearch(allow_model_query_disclosure=True, max_attempts_per_session=2,
                     deep={"model_aliases": ["coding"], "max_topics": 3})

def test_synthesis_can_detect_and_research_an_omitted_domain():
    class IntegrationProviders(DeepProviders):
        def __init__(self):
            super().__init__()
            self.plan["topics"] = self.plan["topics"][:1]
            self.syntheses = 0

        async def model(self, request):
            body = json.loads(request.content)
            if body["messages"][0]["content"] == SYNTHESIS_NOTICE:
                self.syntheses += 1
                if self.syntheses == 1:
                    self.model_calls.append(body)
                    return httpx.Response(200, json={"choices": [{"finish_reason": "stop",
                        "message": {"content": json.dumps({"recommendations": [],
                        "gaps": ["Motion remains unresearched"], "ready": False,
                        "followup_topics": [{"question": "How should walking be represented?", "query": ANIMATION}]})}}]})
            return await super().model(request)

    p = IntegrationProviders()
    with TestClient(p.app(**deep_config())) as client:
        scoped = token(client, public_research=True, live_research=True)
        assert client.post("/v1/chat/completions", headers=auth(scoped), json=prompt()).status_code == 200
        assert p.syntheses == 2
        counts = audit(client, scoped)
        assert counts["deep_followup_topics"] == 1 and counts["deep_syntheses"] == 2
        assert counts["deep_incomplete"] == 1  # new gait domain still needs counterevidence
        assert [x["query"] for path, x in p.broker_calls if path == "/search"] == [ANATOMY, ANIMATION]

def test_concurrent_same_turn_waits_for_one_owned_research_workflow():
    import asyncio
    from modern_harness.gateway_context import Scope
    from modern_harness.live_research import LiveState, LiveDiscovery
    from test_live_research import scope, KEY, RESEARCH

    async def exercise():
        p = DeepProviders()
        state = LiveState()
        started, release = asyncio.Event(), asyncio.Event()

        async def model(request):
            if json.loads(request.content)["messages"][0]["content"] == PLAN_NOTICE:
                started.set()
                await release.wait()
            return await p.model(request)

        async with (
            httpx.AsyncClient(base_url="http://model.example.internal", headers=auth(KEY),
                              transport=httpx.MockTransport(model)) as local,
            httpx.AsyncClient(base_url="http://broker.example.internal", headers=auth(RESEARCH),
                              transport=httpx.MockTransport(p.broker)) as broker,
        ):
            policy = LiveResearch(allow_model_query_disclosure=True, **deep_config())
            discovery = LiveDiscovery(policy, local, broker)
            authorized = Scope.model_validate(scope(public_research=True, live_research=True))
            first = asyncio.create_task(discovery.discover(state, authorized, "Create a giraffe", [], b"turn"))
            await started.wait()
            second = asyncio.create_task(discovery.discover(state, authorized, "Create a giraffe", [], b"turn"))
            await asyncio.sleep(0)
            assert not second.done()
            release.set()
            one, two = await asyncio.gather(first, second)
            assert one == two and one
            assert state.counts["deep_planned"] == 1
            assert state.attempts_used == 3
            assert not state.deep_pending

    asyncio.run(exercise())
