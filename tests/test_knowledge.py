from qdrant_client import QdrantClient
from modern_harness.contracts import Fragment
from modern_harness.knowledge import Knowledge
from modern_harness.lexical import symbols

def fake_embeddings(texts, query=False):
    return [{"index": i, "embedding": [1.0, 0.0, 0.0],
             "sparse": {"indices": [1] if "RPC" in text else [2], "values": [1.0]}}
            for i, text in enumerate(texts)]

def test_exact_symbols():
    assert "RuntimeDatabase::prepare_publication" in symbols("RuntimeDatabase::prepare_publication()")
    assert "prepare_publication" in symbols("RuntimeDatabase::prepare_publication()")
    assert "prepare" not in symbols("prepare_publication")

def test_replace_hybrid_delete(monkeypatch):
    monkeypatch.setenv("EMBED_DIM", "3")
    knowledge = Knowledge(db=QdrantClient(":memory:"), embedder=fake_embeddings)
    knowledge.replace("a.cpp", [Fragment(source="a.cpp", text="RPC RuntimeDatabase::prepare_publication()", line=1),
                                 Fragment(source="a.cpp", text="old_symbol", line=2)])
    knowledge.replace("b.cpp", [Fragment(source="b.cpp", text="RPC prepare_publication", line=1)])
    assert knowledge.search("RPC", source="a.cpp")[0]["source"] == "a.cpp"
    assert len(knowledge.search_symbol("prepare_publication")) == 2
    assert len(knowledge.search_symbol("RuntimeDatabase::prepare_publication")) == 1
    assert not knowledge.search_symbol("Prepare_publication")
    knowledge.replace("a.cpp", [Fragment(source="a.cpp", text="new_symbol", line=1)])
    assert not knowledge.search_symbol("old_symbol")
    assert not knowledge.search_symbol("RuntimeDatabase::prepare_publication")
    knowledge.replace("a.cpp", [])
    assert not knowledge.search_symbol("new_symbol")
    assert knowledge.search_symbol("prepare_publication")[0]["source"] == "b.cpp"

def test_long_line_locations():
    from modern_harness.indexer import chunks
    fragments = list(chunks("a.cpp", "a" * 8000))
    assert len({(f.line, f.offset) for f in fragments}) == len(fragments)


def test_scoped_context_search_embeds_query_once(monkeypatch):
    from uuid import uuid4
    from modern_harness.contracts import SourceMetadata
    monkeypatch.setenv("EMBED_DIM", "3")
    query_calls = []
    def embed(texts, query=False):
        if query:
            query_calls.append(texts)
        return fake_embeddings(texts, query)
    knowledge = Knowledge(db=QdrantClient(":memory:"), embedder=embed)
    ids = [str(uuid4()) for _ in range(3)]
    for i, rid in enumerate(ids):
        knowledge.replace("same.cpp", [Fragment(source="same.cpp", text=f"RPC {i}")],
            SourceMetadata(repository_id=rid, repository_name="repo", repository_root="/fixture",
                           relative_path="same.cpp", digest="a" * 64))
    result = knowledge.search_context("RPC", ids[:2])
    assert query_calls == [["RPC"]]
    assert [g["repository_id"] for g in result["groups"]] == ids[:2]
    assert [[r["text"] for r in g["results"]] for g in result["groups"]] == [["RPC 0"], ["RPC 1"]]


def test_explicit_symbol_policy():
    from modern_harness.context_policy import explicit_symbols
    assert explicit_symbols("Explain A::b, then `find_foo`; ordinary prose A::b") == ["A::b", "find_foo"]
    assert explicit_symbols("How does this work?") == []


def test_reconciliation_catalogue_detects_partial_fragment_loss_and_symbol_lane(monkeypatch):
    from uuid import uuid4
    from modern_harness.contracts import SourceMetadata
    from qdrant_client import models
    monkeypatch.setenv("EMBED_DIM", "3")
    query_calls = []
    def embed(texts, query=False):
        if query:
            query_calls.append(texts)
        return fake_embeddings(texts, query)
    k = Knowledge(db=QdrantClient(":memory:"), embedder=embed)
    scope = str(uuid4())
    metadata = SourceMetadata(repository_id=scope, repository_name="repo", repository_root="/fixture",
                              relative_path="target.cpp", digest="a"*64)
    k.replace("target.cpp", [Fragment(source="target.cpp", text="A::b", line=1),
                             Fragment(source="target.cpp", text="other text", line=2)], metadata)
    for i in range(8):
        name = f"noise{i}.cpp"
        k.replace(name, [Fragment(source=name, text="RPC distractor")],
                  metadata.model_copy(update={"relative_path": name}))
    result = k.search_context("RPC A::b", [scope], limit=2)
    assert query_calls == [["RPC A::b"]]
    assert result["groups"][0]["results"][0]["text"] == "A::b"
    points, _ = k.db.scroll(k.collection, scroll_filter=k.source_filter("target.cpp", scope), limit=10)
    k.db.delete(k.collection, models.PointIdsList(points=[points[0].id]), wait=True)
    records = {row["source"]: row for row in k.sync_state(scope)["sources"]}
    assert records["target.cpp"]["fragments"] == 1 and not records["target.cpp"]["consistent"]
    assert records["noise0.cpp"]["consistent"]
