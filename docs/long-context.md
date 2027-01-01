# Long-context operation (up to 1,048,576 configured tokens)

[Docs](README.md) · [Qualification](qualification.md) · [Concurrency](strata-concurrency.md)

```mermaid
flowchart LR
    A["Agent context / output"] --> B["Gateway token & byte budgets"]
    B --> C["Declared inference ceiling"]
    C --> D["Actual model / KV capacity"]
```

Start with the model's real supported context. Increase the agent request budget, declared ceiling and native configuration together only after measured capacity. A one-million-token configured ceiling is not a guarantee of available memory, recall or native KV isolation.

This is ordinary Harness project operation, not a benchmark mode or a new
inference scheduler. The existing Strata profile and native queue remain
under their owner's control. No model, profile, KV cache or context setting
on the inference engine is changed automatically.

## One explicit configuration

In the canonical `harness.toml` shared across the worker and service hosts,
merge the following into the existing tables. The example is conditional on
the actual loaded model/profile supporting the declared inference ceiling:

```toml
[inference]
# Keep your existing backend, model_id and profile.
context_limit = 1048576
request_timeout_seconds = 1800

[gateway]
# This is a byte limit, NOT a token limit.
request_limit_bytes = 16777216

[agent]
context = 1000000
output = 32768
```

The previous compatibility ceiling is 262,144 tokens when
`inference.context_limit` is absent. Declaring a lower ceiling also enforces
it at configuration validation and scoped gateway registration. Declared
capacity applies to all configured aliases; when aliases map to different
models, declare a ceiling safe for all of them. The absolute supported
configuration limit is 1,048,576 tokens. Output must be smaller than context.
The declared ceiling does not detect or change actual backend capabilities.

The worker derives the OpenCode V2 provider's context/output limits from the
same configuration. The gateway rejects a session that exceeds the deployed
ceiling; long-context session registration must acknowledge the exact
context/output values. LiteLLM and Gateway inherit the configured inference
timeout; OpenCode's existing header timeout also accounts for retrieval,
research (when enabled), and the upstream wait. There is no automatic retry,
silent downscaling or disabling of compaction. Check the actual installed
OpenCode version's effective configuration and compaction behavior (including
native project overrides); these are still target-host acceptance items.
The example leaves 48,576 tokens between client configuration and declared
backend ceiling; this is deliberate headroom, not proof of actual availability.

The default byte cap is 8 MiB; explicit overrides are bounded to 32 MiB to
limit request memory. Ordinary requests without an enriched scope are still
passed through unchanged within the byte cap. A client/transport/LiteLLM or
backend may impose tighter limits. Raising only the HTTP byte cap does not
raise native context.

## Optional model tokenizer (recommended)

On the **gateway owner**, supply the locally installed tokenizer JSON of
the exact served model, not an embedding tokenizer or unrelated vocabulary.
Reference the artifact by SHA-256, for example after `sha256sum tokenizer.json`.
Merge the following into the same canonical configuration (replace the digest
with the actual value):

```toml
[gateway.tokenizers.coding]
path = "/path/to/model/tokenizer.json"
sha256 = "<the verified 64-character lowercase SHA-256>"
```

The generated deployment verifies the artifact and mounts it read-only only in
the Gateway container. The gateway verifies the digest again when loading, and
disables any tokenizer artifact truncation or padding. There is no model
download, network lookup, remote code or model chat-template execution. An
invalid declared tokenizer fails startup rather than silently switching.
For local gateway development or the optional tokenizer-based diagnostics,
install the explicit package extra `modern-harness[tokenizer]` (the gateway
image includes it).

For text requests the tokenizer counts **serialized JSON** including history,
tools and tool results, while output and template/estimator overhead are
reserved independently. This is the actual provided tokenizer, not exact
backend template accounting. Model-specific chat formatting, special tokens,
hidden prefixes and native context consumption must be measured against the
served backend. If the artifact is not configured, long/project scopes use
the existing heuristic, explicitly marked as estimated; older unscoped
registration behavior retains the conservative byte envelope.

Reference injection has a separate 12,000-byte/12-item cap and a final
whole-request context check. The gateway skips automatic retrieval when the
remaining budget is insufficient or inline media cannot be counted. It does
not truncate the user's history, rewrite generation settings or reject a
potentially valid native request solely on an estimate. Large tokenization and
final request accounting are performed off the event loop.

The existing project event chain records `context_input_count` and
`context_remaining` with methods `tokenizer_json`, `estimated_json`, or
`byte_envelope`. Backend-reported numeric `usage` (when available in bounded
JSON/SSE frames) is observed without changing response bytes; project events
`backend_prompt_tokens`, `backend_completion_tokens` and
`backend_total_tokens` share the request trace. The gateway does not request
extra usage or infer counts if the backend omits them. No raw content is
exported. These are comparison signals, not measured capacity or proof of
native context sufficiency.

## Deployment and acceptance

Update the worker installation and recreate the generated Gateway and routing
containers with the same canonical configuration (see [deployment](deployment.md)).
The Gateway image must be rebuilt for the tokenizer dependency. Strata itself
is not restarted or reconfigured by the diagnostics.

On the owner placing inference (which may differ from the agent owner):

```sh
harness inference capacity
```

This reports the owner declaration and local runtime version if available,
and explicitly reported context metadata from the configured direct
`/v1/models` route for the selected model ID. Missing metadata stays unknown.
A reported limit is not a measured working window.

Only when the server is idle and adequate memory is available, increase a
synthetic nonce-recall workload gradually. Start with a byte workload, then
optionally size it with the same tokenizer (on the inference owner, using an
independent local path and matching digest):

```sh
harness inference context-check --idle-confirmed --input-bytes 64000 --out context-small.json
harness inference context-check --idle-confirmed --input-tokens 250000 \
  --tokenizer /path/to/model/tokenizer.json --tokenizer-sha256 ACTUAL_SHA256 \
  --output-tokens 1024 --out context-250k.json
```

Repeat at larger sizes only after inspecting usage, exact marker recall,
latency, memory and configuration. Text-token count excludes the native
chat template; report backend usage separately. A successful workload does
not qualify the native maximum, physical KV isolation, batching, fairness,
or real application quality. No additional inference scheduler was added.
Actual Strata parallelism and full physical KV-cache isolation remain
explicitly deferred.
