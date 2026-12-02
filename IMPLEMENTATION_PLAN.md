# Implementation status

- [x] Compose baseline, gateway, CPU embedding worker, knowledge REST/MCP, SQLite notes, CLI, dashboard provisioning, basic tests.
- [x] Implement hybrid BM25/dense retrieval, lexical symbol lookup, C++/Python syntax-aware chunking, source filters and embedding-model-versioned collections.
- [x] Add retrieval, syntax, REST authorization and memory tests; add knowledge operation metrics.
- [ ] Validate the new tests in CI; run real embedding models, full Compose gateway streaming/tool calls, MCP clients and distributed hosts.
- [ ] Evaluate retrieval quality against representative repositories, including semantic qualified-symbol resolution and token-aware chunking.
- [ ] Transactional indexing generations, multi-process writer coordination, per-scope authorization and backup/restore drills.
- [ ] OpenTelemetry instrumentation, Phoenix traces, model benchmarks, worker lifecycle and Wake-on-LAN.
- [ ] Pin all images by digest and lock Python dependencies after compatibility validation.
