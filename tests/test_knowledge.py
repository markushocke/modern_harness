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
