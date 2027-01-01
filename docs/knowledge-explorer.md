# Knowledge Explorer

[Docs](README.md) · [Knowledge](knowledge.md) · [Projects](project-operations.md)

For an enrolled project, use the owner-side, scoped Explorer:

```bash
harness project explorer demo
```

Inspect sources, fragments and provenance without granting the project access to another project's data. The browser endpoint below is the existing **administrator/global** Explorer, not the project-scoped view.

Open `http://<server>:8001/explorer` in a browser on the trusted network after rebuilding
the server. Enter the configured Harness API key. The static UI has no external assets
and holds the key in this tab's memory, not local storage or a URL; data requests
use the bearer-protected REST API. Use TLS/VPN when the network is not trusted.
The Explorer shows actual persisted snapshots, not live files and not chat logs.

- Inventory counts for sources, fragments and notes.
- Checkout selection including old unscoped data and note-only scopes.
- Paginated source list and original fragment contents in source order.
- Source path, stored content hash, indexing time and checkout identity.
- Hybrid search (RRF score is not confidence), or exact lexical symbol lookup.
- Explicit note listing and deletion; source removal with confirmation (original
  files are untouched). The next enrolled checkout sync restores eligible tracked sources automatically.
- Candidate review and session outcomes, including observed verification and injected references; see [consolidation](consolidation.md).

CLI equivalents:

```bash
harness knowledge stats
harness knowledge repositories
harness knowledge sources --repository-id <checkout-id>
harness knowledge inspect /absolute/source.cpp --repository-id <checkout-id>
harness knowledge search "RPC transport" --repository-id <checkout-id>
harness knowledge symbol RuntimeDatabase --repository-id <checkout-id>
harness knowledge notes --repository-id <checkout-id>
harness knowledge outcomes --repository-id <checkout-id>
```

Omit checkout ID for shared inventory/search/notes; use `legacy` for pre-upgrade
unscoped sources. A checkout ID is derived from a random persistent local installation
ID (in the manifest directory) and resolved checkout path. Different clients or paths
are deliberately distinct. Keep that ID file with the index manifest during backup.
Current source metadata is attached to fragments. No old collection is deleted;
the Explorer shows the active embedding-model collection, including legacy v2 points.
When upgrading, run indexing once per checkout. A new manifest namespace ensures a
full first synchronization, then incremental updates resume. Old unscoped data may
appear alongside newly scoped data. Inspect and explicitly remove old sources only
when desired; prior notes remain visible under their old absolute-path scope.
No timestamps are fabricated for legacy entries.

Current inventory aggregates metadata by scanning the active collection in bounded
Qdrant pages (no embeddings/text loaded for inventory), and paginates results in the API.
For very large installations a durable source catalogue is a future optimization.
Knowledge still uses one shared trust domain; scoped search is convenience, not ACL.
Curated research and bounded lifecycle learning are opt-in; see [consolidation](consolidation.md).


For optional comparative public research, select **Public research** and open
**Candidate lessons**. The source relation identifies supporting or
contradicting evidence. Multiple origins are not independently verified;
conflicted claims cannot be approved. Other pending claims need the existing
independent operator review key. Session outcomes link retained comparative
candidates and display research counts. Only current approved claims are
eligible for retrieval; public scope and learning must both be enabled.
