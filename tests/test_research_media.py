"""Public media fixtures, no real Internet or vision service required."""
import base64
import hashlib
import io
import json
from datetime import datetime, timezone

import httpx
import pymupdf
import pytest
from PIL import Image
from fastapi.testclient import TestClient

from modern_harness.intelligence_gateway import SESSION_PATH
from modern_harness.research import decode_media, PublicImage, search_public
from modern_harness.research_visual import VISUAL_NOTICE
from modern_harness.research_analysis import ResearchExport
from test_deep_research import DeepProviders, deep_config, audit, A
from test_live_research import token, auth, prompt, ADMIN, RESEARCH

QUERY = "giraffe lateral anatomy reference photographs"
PAGES = ["https://nature.example.org/photo", "https://museum.example.net/photo"]
URLS = ["https://nature.example.org/photo.jpg", "https://museum.example.net/photo.jpg"]


def png(color="green"):
    out = io.BytesIO()
    Image.new("RGB", (1400, 700), color).save(out, format="PNG")
    return out.getvalue()


def normalized(raw, url):
    data = decode_media(raw, "image/png")
    return PublicImage(requested_url=url, canonical_url=url, retrieved_at=datetime.now(timezone.utc),
        content_type="image/png", raw_sha256=hashlib.sha256(raw).hexdigest(),
        image_sha256=hashlib.sha256(base64.b64decode(data["data"])).hexdigest(), **data)


def test_pdf_and_image_subprocess():
    with pymupdf.open() as pdf:
        pdf.new_page().insert_text((72,72), "A measured animal body segment.")
        pdf.new_page().insert_text((72,72), "Second measurement.")
        raw = pdf.tobytes()
    decoded = decode_media(raw, "application/pdf")
    assert "[PDF page 1]" in decoded["text"] and "Second measurement." in decoded["text"]
    assert decoded["truncated"] is False
    media = normalized(png(), URLS[0])
    assert (media.width, media.height) == (1024, 512)
    with pytest.raises(ValueError):
        decode_media(png(), "image/jpeg")
    with pytest.raises(ValueError):
        decode_media(b"%PDF-1.0 invalid", "application/pdf")
    with pytest.raises(ValueError):
        PublicImage.model_validate({**media.model_dump(), "image_sha256": "0"*64})


def test_image_search_excludes_private_dynamic_and_nonpublic_urls():
    def respond(request):
        assert request.url.params["categories"] == "images"
        return httpx.Response(200, json={"results": [
            {"url": PAGES[0], "img_src": URLS[0]},
            {"url": PAGES[1], "img_src": URLS[1] + "?token=abc"},
            {"url": PAGES[1], "img_src": "https://127.0.0.1/image"},
        ]})
    data = search_public("http://search.example.internal", QUERY, images=True, transport=httpx.MockTransport(respond))
    assert data["results"] == [{"url": PAGES[0], "title": "", "snippet": "", "image_url": URLS[0]}]


class MediaProviders(DeepProviders):
    def __init__(self, fail=False):
        super().__init__()
        self.plan["topics"][0]["visual_query"] = QUERY
        self.images = {u: normalized(png(c), u) for u, c in zip(URLS, ["red", "green"])}
        self.fail = fail
        self.docs[A] = self.docs[A].model_copy(update={"content_type": "application/pdf"})
        self.visual_calls = []

    async def broker(self, request):
        path = request.url.path
        body = json.loads(request.content)
        if path not in ("/search-images", "/fetch-image"):
            return await super().broker(request)
        assert request.headers["authorization"] == "Bearer " + RESEARCH
        self.broker_calls.append((path, body))
        if path == "/search-images":
            assert body == {"query": QUERY}
            return httpx.Response(200, json={"results": [{"url": p, "image_url": u} for p, u in zip(PAGES, URLS)]})
        return httpx.Response(200, json=self.images[body["url"]].model_dump(mode="json"))

    async def model(self, request):
        body = json.loads(request.content)
        if body["messages"][0]["content"] != VISUAL_NOTICE:
            return await super().model(request)
        self.visual_calls.append(body)
        assert body["model"] == "coding-dense" and body["reasoning_effort"] == "high"
        images = [item["image_url"]["url"] for item in body["messages"][1]["content"] if item["type"] == "image_url"]
        assert len(images) == 2 and all(url.startswith("data:image/jpeg;base64,") for url in images)
        if self.fail:
            return httpx.Response(400)
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {
            "content": json.dumps({"observations": ["Visible lateral profile differs."],
                                   "limitations": ["Perspective affects comparison."]})}}]})


@pytest.mark.parametrize("fail", [False, True])
def test_optional_vision_is_separate_from_text_evidence(fail):
    p = MediaProviders(fail)
    settings = deep_config(pdf_documents=True, visual={"model_alias": "coding-dense"}, record_reports=True)
    settings["max_attempts_per_session"] = 4
    with TestClient(p.app(**settings)) as client:
        scoped = token(client, public_research=True, live_research=True)
        assert client.post("/v1/chat/completions", headers=auth(scoped),
                           json=prompt("Design a realistic walking giraffe")).status_code == 200
        counts = audit(client, scoped)
        assert counts["deep_pdf_documents"] == 1
        assert counts["deep_visual_calls"] == 1
        assert counts["deep_visual_images"] == 2
        assert counts["deep_incomplete" if fail else "deep_reviewed"] == 1
        final = str(p.model_calls[-1])
        assert ("Advisory visual comparison" in final) == (not fail)
        assert "data:image/jpeg;base64," not in final
        export = ResearchExport.model_validate(client.get(SESSION_PATH + "/live-documents",
            headers={**auth(ADMIN), "X-Harness-Session": scoped}).json())
        assert len(export.findings) == 2
        assert all(url not in export.model_dump_json() for url in URLS)
        assert all(body["allow_pdf"] for path, body in p.broker_calls if path == "/fetch")


def test_visual_disabled_never_searches_images_and_pdf_requires_opt_in():
    p = MediaProviders()
    with TestClient(p.app(**deep_config())) as client:
        scoped = token(client, public_research=True, live_research=True)
        assert client.post("/v1/chat/completions", headers=auth(scoped), json=prompt()).status_code == 200
        assert not p.visual_calls
        assert all(path not in ("/fetch-image", "/search-images") for path, _ in p.broker_calls)
        assert all("allow_pdf" not in body for path, body in p.broker_calls if path == "/fetch")
        assert "deep_pdf_documents" not in audit(client, scoped)
