# Knowledge and retrieval

[Docs](README.md) · [Explorer](knowledge-explorer.md) · [Projects](project-operations.md)

```mermaid
flowchart LR
    S["Approved sources"] --> F["Bounded fragments"]
    F --> D["Dense embeddings"]
    F --> B["Sparse lexical index"]
    D --> Q["Qdrant hybrid search"]
    B --> Q
    Q --> R["Ranked references"]
```

For a registered project, inspect its scoped knowledge using `harness project explorer demo`. The global index/search commands below are legacy owner diagnostics, not project-isolated retrieval.

The v2 index combines dense embeddings and BM25 sparse vectors in Qdrant, with reciprocal rank fusion. The server calls the worker's private hybrid embedding API. The default multilingual E5 model is listed by Python FastEmbed; other supported models may be configured with matching dimensions.

```bash
harness index /path/to/repository --force
harness search "RPC transport architecture"
harness symbol "RuntimeDatabase::prepare_publication"
```

Search supports an exact source-path filter via `--source`. MCP exposes `knowledge_search` and `repository_search_symbol`. Symbol lookup is case-sensitive and lexical, including qualified names literally present in the text; it does not resolve namespaces, types, declarations or references like a compiler. Tree-sitter locates C++ and Python syntax boundaries, with line-based fallback for parse errors. Very long fragments are bounded by characters; model tokenization may truncate them.

## OpenCode V2: unified local knowledge MCP

Use the [managed worker setup](worker-managed.md) or merge
[the V2 MCP configuration](../integrations/opencode/opencode-v2-mcp.json)
with your existing provider. The `harness_knowledge` local stdio server runs
with the agent's permissions and uses authenticated REST via the same server.
It exposes `index_repository`, `search`, `find_symbol`, `list_sources`,
`inspect_source`, `search_notes`, `save_note`, `statistics`,
`list_repositories`, `index_workspace`, `search_workspace` and worker-local
`index_status`.
The remote HTTP MCP remains compatible for other clients; the managed worker
does not need it. Replace previous `harness` / `harness_worker` entries.
An MCP initialization instruction describes explicit index and note policy;
it is not a technical permission check.

The working directory selects the current approved Git checkout. MCP retrieval is
checkout-scoped by default; named managed workspaces permit explicit approved
repository aliases and grouped searches. Local CLI and Explorer offer all-checkout inspection.
The persisted installation ID and checkout path identify new sources and notes.
See [Knowledge Explorer](knowledge-explorer.md) for status, migration and limits.
Optional managed background indexing and the file watcher are described in [Knowledge lifecycle](knowledge-lifecycle.md).

## Migration

Upgrade server and worker together. Configure both with the same model and dimension. Existing v1 collections are not automatically deleted. The v2 collection name depends on model and dimension; re-run indexing after upgrades or model changes. Keep backups before removing old collections. Use `--force` when restoring or rebuilding an index.

## Limits

Single server process, single trust domain. Source replacement prepares vectors before writes and serializes local readers and writers, but Qdrant upsert and cleanup are separate operations, not crash-atomic. New source replacements are scoped by checkout ID and absolute path; legacy unscoped writes remain separate. Index only approved directories and never include secrets. No automatic agent-output ingestion.

Tests use synthetic embeddings to exercise retrieval mechanics without downloading models. Real-model retrieval quality and distributed deployment still require validation.
