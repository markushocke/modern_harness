import os, tempfile, threading, time, socket, uuid, hashlib
from pathlib import Path
os.environ["HARNESS_API_KEY"] = "synthetic-browser-test-key"
os.environ["HARNESS_REVIEW_KEY"] = "synthetic-operator-review-key"
os.environ["EMBED_DIM"] = "3"
db_dir = tempfile.TemporaryDirectory(prefix="mh-browser-")
os.environ["MEMORY_DB"] = str(Path(db_dir.name) / "memory.db")
from modern_harness import service
from modern_harness.knowledge import Knowledge
from modern_harness.contracts import Fragment, SourceMetadata, PUBLIC_RESEARCH_ID, PublicProvenance
from modern_harness.memory import save_note
from modern_harness.learning import Candidate, propose
from modern_harness.outcomes import Outcome, record
from datetime import datetime, timezone
from qdrant_client import QdrantClient
from playwright.sync_api import sync_playwright, expect
import uvicorn
def embeddings(texts, query=False):
    return [{"index": n, "embedding":[1.,0.,0.],"sparse":{"indices":[1],"values":[1.]}} for n,_ in enumerate(texts)]
k=Knowledge(db=QdrantClient(":memory:"),embedder=embeddings)
rid=str(uuid.uuid4())
for n in ("src/runtime.cpp", "docs/architecture.md", "src/rpc/dispatcher.cpp"):
    path="/projects/modern_runtime/"+n
    k.replace(path,[Fragment(source=path,text="RuntimeDatabase::prepare_publication()\n<svg onload='alert(1)'>\nRPC transport example",line=1),
                    Fragment(source=path,text="struct RuntimeDatabase { int publications; };",line=22)],
              SourceMetadata(repository_id=rid,repository_name="modern_runtime",repository_root="/projects/modern_runtime",relative_path=n,digest="a"*64))
save_note(rid,"Synthetic project checkpoint")
candidate = propose(k, Candidate(repository_id=rid, kind="fact", claim="<svg onload='alert(1)'> Synthetic lesson",
    model="manual", evidence=[{"source":"/projects/modern_runtime/src/runtime.cpp","line":1,"digest":"a"*64}]))
public_evidence = []
for url, relation in (
        ("https://docs.example.org/cpp/cancellation", "supports"),
        ("https://other.example.org/guide", "contradicts")):
    text = "Synthetic public evidence " + relation
    digest = hashlib.sha256(text.encode()).hexdigest()
    meta = SourceMetadata(repository_id=PUBLIC_RESEARCH_ID, repository_name="Public research",
        repository_root="public-research", relative_path=url, digest=digest,
        public_source=PublicProvenance(requested_url=url, canonical_url=url,
            retrieved_at=datetime.now(timezone.utc).isoformat(), content_type="text/plain",
            raw_sha256=digest, text_sha256=digest, truncated=False, license_note="Synthetic reviewed test permission"))
    k.replace(url, [Fragment(source=url, text=text)], meta)
    public_evidence.append({"source": url, "line": 1, "digest": digest, "relation": relation})
public_candidate = propose(k, Candidate(repository_id=PUBLIC_RESEARCH_ID, kind="fact",
    claim="Synthetic contested claim", model="coding", evidence=public_evidence))
record(Outcome(session_id=uuid.uuid4(), primary=rid, repositories=[rid],
              completed_at=datetime.now(timezone.utc), state="completed", exit_code=0,
              changed_sources=1, removed_sources=0, verification="not_run",
              gateway={"decisions": {"enriched": 2}, "injected_items": 3,
                       "live_research": {"planned": 1, "searches": 1, "documents": 1, "retained": 1,
                                         "analysis_attempts": 1, "findings": 1, "conflicted": 1, "retained_findings": 1},
                       "public_candidates": [public_candidate["id"]],
                       "live_references": [{"source": "https://docs.example.org/cpp/cancellation",
                                            "digest": "b" * 64, "retrieved_at": datetime.now(timezone.utc)}]},
              session_memory={"status":"ok","sessions":2,"new_turns":3,"edited_sessions":0,"truncated":False},
              candidates=[{"repository_id": rid, "lesson_id": candidate["id"]}]))
service.Knowledge=lambda:k
sock=socket.socket()
sock.bind(("127.0.0.1",0))
port=sock.getsockname()[1]
server=uvicorn.Server(uvicorn.Config(service.app, log_level="error"))
thread=threading.Thread(target=server.run,kwargs={"sockets":[sock]},daemon=True)
thread.start()
for _ in range(100):
    if server.started: break
    time.sleep(.05)
url=f"http://127.0.0.1:{port}/explorer"
with sync_playwright() as p:
    browser=p.chromium.launch(headless=True,args=["--no-sandbox"])
    page=browser.new_page(viewport={"width":1440,"height":920})
    errors=[]
    page.on("pageerror",lambda e: errors.append(str(e)))
    page.goto(url)
    page.locator("#key").fill(os.environ["HARNESS_API_KEY"])
    page.get_by_role("button",name="Connect",exact=True).click()
    page.locator("#sources .source").first.wait_for()
    assert page.locator("#source-count").inner_text()=="5"
    page.locator("#scope").select_option(rid)
    expect(page.locator("#sources .source")).to_have_count(3)
    page.locator("#sources .source").first.click()
    page.locator("#fragments pre").first.wait_for()
    assert "<svg onload='alert(1)'>" in page.locator("#fragments pre").first.inner_text()
    assert page.locator("#fragments svg").count()==0
    page.screenshot(path="/tmp/mh-explorer-desktop.png",full_page=True)
    page.locator("#tab-search").click()
    page.locator("#query").fill("RPC")
    page.locator("#search-form button").click()
    page.locator("#search-results .fragment").first.wait_for()
    page.locator("#search-results button").first.click()
    page.locator("#fragments pre").first.wait_for()
    page.locator("#tab-notes").click()
    page.locator("#notes pre").first.wait_for()
    assert "Synthetic project checkpoint" in page.locator("#notes pre").first.inner_text()
    page.on("dialog",lambda dialog:dialog.accept())
    page.locator("#tab-lessons").click()
    expect(page.locator("#lessons pre").first).to_contain_text("Synthetic lesson")
    assert page.locator("#lessons svg").count() == 0
    page.locator("#review-key").fill(os.environ["HARNESS_REVIEW_KEY"])
    page.get_by_role("button",name="Approve",exact=True).click()
    expect(page.locator("#lessons header").first).to_contain_text("APPROVED")
    page.locator("#tab-outcomes").click()
    expect(page.locator("#outcomes header").first).to_contain_text("verification: not_run")
    expect(page.locator("#outcomes-meta")).to_contain_text("2 enriched requests")
    expect(page.locator("#outcomes")).to_contain_text("Live web research: 1 plans")
    expect(page.locator("#outcomes")).to_contain_text("https://docs.example.org/cpp/cancellation")
    page.get_by_role("button", name="Inspect lesson").first.click()
    expect(page.locator("#outcomes pre").first).to_contain_text("Synthetic lesson")
    expect(page.locator("#outcomes")).to_contain_text("1 conflicted")
    expect(page.locator("#outcomes")).to_contain_text("Local session memory: ok · 2 sessions · 3 new turns")
    page.locator("#outcomes li").filter(has_text="Public research candidate").get_by_role("button", name="Inspect lesson").click()
    expect(page.locator("#outcomes")).to_contain_text("Synthetic contested claim")
    expect(page.locator("#outcomes")).to_contain_text("CONTRADICTS")
    page.locator("#tab-notes").click()
    page.get_by_role("button",name="Delete note").click()
    expect(page.locator("#note-count")).to_have_text("0")
    expect(page.locator("#notes .note")).to_have_count(0)
    page.locator("#tab-sources").click()
    page.locator("#sources .source").first.click()
    page.locator("#remove-source").wait_for()
    page.locator("#remove-source").click()
    expect(page.locator("#source-count")).to_have_text("4")
    expect(page.locator("#sources .source")).to_have_count(2)
    page.set_viewport_size({"width":390,"height":844})
    page.locator("#sources .source").first.click()
    page.locator("#fragments pre").first.wait_for()
    page.screenshot(path="/tmp/mh-explorer-mobile.png",full_page=True)
    page.locator("#scope").select_option(PUBLIC_RESEARCH_ID)
    page.locator("#tab-lessons").click()
    expect(page.locator("#lessons")).to_contain_text("Contradictory evidence")
    expect(page.locator("#lessons")).to_contain_text("CONTRADICTS")
    expect(page.get_by_role("button", name="Approve", exact=True)).to_have_count(0)
    expect(page.locator("#lessons")).to_contain_text("1 supporting")
    page.get_by_text("Resolve contradictory evidence", exact=True).click()
    resolution = page.locator("#lessons .resolution")
    resolution.get_by_role("textbox", name="Revised claim", exact=True).fill("Revised synthetic claim with conditions")
    resolution.get_by_role("textbox", name="Reason for this correction", exact=True).fill("The second document qualifies the scope.")
    resolution.locator("select").nth(0).select_option("supports")
    resolution.locator("select").nth(1).select_option("qualifies")
    page.locator("#review-key").fill(os.environ["HARNESS_REVIEW_KEY"])
    resolution.get_by_role("button", name="Create pending revision").click()
    expect(page.locator("#lessons")).to_contain_text("Revised synthetic claim with conditions")
    expect(page.locator("#lessons")).to_contain_text("Operator resolution of #")
    expect(page.get_by_role("button", name="Approve", exact=True)).to_have_count(1)
    for panel in page.locator("#workspace .panel:visible").all():
        bounds = panel.bounding_box()
        assert bounds and bounds["x"] >= 0 and bounds["x"] + bounds["width"] <= 391
    page.locator("#logout").click()
    assert page.locator("#workspace").is_hidden()
    assert page.locator("#fragments").inner_text()==""
    assert not errors, errors
    browser.close()
server.should_exit=True
thread.join(timeout=3)
print("Browser E2E: passed – connect, scope inventory, inspect literal HTML, hybrid search, note/source deletion, mobile width and logout")
