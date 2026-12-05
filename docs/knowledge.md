# Knowledge and retrieval

The v2 index combines dense embeddings and BM25 sparse vectors in Qdrant, with reciprocal rank fusion. The server calls the worker's private hybrid embedding API. The default multilingual E5 model is listed by Python FastEmbed; other supported models may be configured with matching dimensions.

```bash
harness index /path/to/repository --force
harness search "RPC transport architecture"
harness symbol "RuntimeDatabase::prepare_publication"
```

Search supports an exact source-path filter via `--source`. MCP exposes `knowledge_search` and `repository_search_symbol`. Symbol lookup is case-sensitive and lexical, including qualified names literally present in the text; it does not resolve namespaces, types, declarations or references like a compiler. Tree-sitter locates C++ and Python syntax boundaries, with line-based fallback for parse errors. Very long fragments are bounded by characters; model tokenization may truncate them.

## OpenCode V2: local write tools

Install the CLI on the machine running OpenCode (for example with `pipx install -e .` in the Modern Harness checkout; re-install after dependency changes). Merge [the V2 MCP configuration](../integrations/opencode/opencode-v2-mcp.json) into the project or global OpenCode configuration, keeping the existing provider and agent settings. Use the actual knowledge server address in both URLs and supply the existing `HARNESS_API_KEY` environment variable. The remote MCP server remains responsible for reads. The local stdio server runs in the current workspace and submits authenticated REST writes to the same server.

- `harness_worker_repository_index`: detects the Git root, synchronizes tracked supported files, and returns counts and scope. Uses the same manifest as the CLI, including deleted sources and unchanged-file skipping. Call at the start of authorized work and after relevant changes, not on every prompt.
- `harness_worker_memory_remember`: persists an explicitly approved note under the absolute Git root. Retrieve it with `harness_memory_search` using that scope.
- OpenCode starts the local process; no additional listening port, server rebuild, background daemon, or manual indexing command is necessary when the agent calls the tool.

Only enable indexing in approved repositories. Git-tracked content can contain secrets even when common credential paths and OpenCode config files are excluded. New untracked files are not indexed until tracked. Notes and source files remain distinct; checkpoints in the working tree are authoritative. Multiple repositories use separate local manifest entries, but the server still uses its shared index and exact source filters. No automatic filesystem watcher or repository-prefix retrieval filter is implemented yet.

## Migration

Upgrade server and worker together. Configure both with the same model and dimension. Existing v1 collections are not automatically deleted. The v2 collection name depends on model and dimension; re-run indexing after upgrades or model changes. Keep backups before removing old collections. Use `--force` when restoring or rebuilding an index.

## Limits

Single server process, single trust domain. Source replacement prepares vectors before writes and serializes local readers and writers, but Qdrant upsert and cleanup are separate operations, not crash-atomic. Source paths are currently absolute; avoid collisions between clients with identical paths. Index only approved directories and never include secrets. No automatic agent-output ingestion.

Tests use synthetic embeddings to exercise retrieval mechanics without downloading models. Real-model retrieval quality and distributed deployment still require validation.
