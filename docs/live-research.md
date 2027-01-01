# F — Live, task-driven public research

[Docs](README.md) · [Projects](project-operations.md) · [Observability](observability.md)

```mermaid
flowchart LR
    G["Gateway · task gap"] --> Q["Approved public query"]
    Q --> B["Isolated research broker"]
    B --> S["SearXNG"]
    B --> F["Bounded public fetch"]
    S --> F
    F --> E["Source evidence"]
    E --> G
```

Public research is optional and may disclose model-generated search terms. Enable it at deployment and project scope only when that disclosure is permitted. Search, fetch, synthesis and evidence quality are distinct: a completed search is not a verified answer.

The existing Intelligence Gateway is the composition root. Keep the same
OpenAI-compatible /v1 endpoint, trusted local inference alias, Knowledge and
separate Research Broker. No new service, port, database or agent framework.

## Activation with the canonical TOML

Harness can provision SearXNG with JSON search enabled in the separate research
Compose project. Place the broker and engine on any suitable hosts; colocate
them to avoid publishing the search engine. Example:

    [deployment]
    # merge into your existing section:
    private_network = true
    research_egress = true

    [placement.research]
    host = "storage"

    [placement.searxng]
    host = "storage"
    runtime = "compose" # default; no manual Docker setup

    [gateway]
    intelligence = true

    [intelligence.lifecycle]
    enabled = true
    # optional, same existing independent review key:
    publish_outcomes = true

    [intelligence.lifecycle.research.live]
    allow_model_query_disclosure = true
    max_attempts_per_session = 6
    max_documents = 2
    timeout_seconds = 45
    # Optional additional deny terms for proposed public queries. Not topics.
    # private_terms = ["internal-product-name", "private-repository-name"]

Merge sections; do not duplicate them. The placement host name is logical and
must exist in hosts. Harness renders JSON-enabled search settings, creates a
persistent cache volume and an independent 0600 service-local secret in the
owner's deployment state, and uses the existing apply/status/logs/start/stop/down
lifecycle. The colocated broker uses `http://searxng:8080`; separated managed
hosts use the advertised DNS name and private port 8888 (or `port` override).
Restrict a separated search listener to the broker; it is not authenticated.
No port is published for a colocated engine. For an existing independently
operated instance, use `runtime = "external"` and its `url` instead.
The managed broker **and search engine** require operator-enforced
egress/firewall isolation (including DNS, IPv6, private/metadata networks)
as in intelligence-next.md; allow only necessary service-to-service traffic.
`research_egress = true` acknowledges that policy, not firewall installation.
An external broker must honor the same authenticated /search and /fetch contracts.

Use the existing independent research key: harness key set research on the
broker owner and gateway owner (same value, skip if already saved there).
The key is never passed to OpenCode, MCP, inference, or Knowledge. It must
differ from both ordinary API and gateway administrator keys. Upgrade the
trusted non-editable package and rebuild/apply on the owners affected by
the changed deployment: broker, Gateway, and Knowledge (new Explorer),
using harness deploy apply --install. Existing volumes/keys stay in place.
`harness deploy logs searxng` shows managed engine logs on its owner.
Health checks verify local readiness without issuing public search queries;
the gateway-check below verifies actual research.
On the agent host update the package and use the same TOML. Daily entry point:
harness work . (or harness work . --lan).

## What happens during a task

1. An authorized host registers a scoped session with live research enabled.
   Ordinary API keys, unregistered clients, raw learning/model benchmarks
   and default deployments cannot start live research. The Gateway requires
   both its own deployment policy and the scope permission.
2. On eligible fresh user text, after scoped retrieval, the Gateway asks the
   configured trusted local model for a minimal JSON plan: a generic public
   query or null. It gives the planner only the latest user text and aggregate
   evidence counts (including a simple public lexical-overlap count); no full
   conversation, tool outputs, retrieved code, repository IDs or credentials.
   This is heuristic gap detection, not verified understanding.
3. A proposed query passes bounded syntax and obvious secret/URL/address/
   private-term checks. The Gateway sends only that query to the independently
   authenticated broker. The broker searches SearXNG and fetches a bounded
   number of public HTTPS text/HTML results. There is no topic or source
   allowlist for discovery. The model cannot specify fetch URLs. The broker
   checks public DNS addresses, pins TLS connections and validates redirects.
4. Validated text/digest/time/source evidence enters the **same** inference
   call as bounded untrusted reference excerpts, prioritized alongside code
   and lessons. No rewriting of upstream response/SSE. Inference still goes
   ahead if planning, searching or fetching fails. Identical turns and tool
   continuations reuse bounded evidence instead of making more calls.
5. If a gap is encountered mid-task, the agent can call the existing
   **harness_knowledge.research_public_web(question)** MCP tool. It sends a
   generic question to the scoped Gateway, not to the broker; the same local
   planner, secret checks, time and attempt budgets apply. This lets the agent
   request another public concept after inspecting code or an error without
   exposing tool/command contents by default. It returns untrusted excerpts,
   not commands; no tool is executed by the Gateway.
6. On normal session return, the trusted host may collect bounded transient
   documents with the independent admin credential, revoke the session, and
   import eligible public evidence into the existing Knowledge scope.

The default is six total research attempts for both paths per managed session,
two attempted fetches per search, a 45-second per-attempt deadline, and two
concurrent live discovery operations per gateway process. Repeated questions
do not spend another attempt. The service bounds document reads and retained
in-memory text to 1 MiB per session; snippets remain bounded. There is no
background crawling or retry loop. The inference backend may need time to
abort an interrupted planner; actual target latency/cancellation is an
acceptance item.

## Privacy and trust — important

Activating live research authorizes model-generated search terms to leave
the private system. Neither a prompt instructing a model to summarize
nor a regex/denylist can **prove** that a term is public. Arbitrary names,
facts or paraphrases can disclose private information or encode it. Treat
this as opt-in for tasks with permission for such disclosure; keep live
research absent for confidential deployments/tasks. Using no live policy
retains the previous strict local operation (optional fixed curated topics
are still separate). Use harness work . --no-live-research for a confidential
session without disabling indexing/verification/learning, or set
allow_live_research = false in the existing lifecycle project entry to veto
live research whenever that checkout is included in a workspace. The
curated source/topic mechanism is separate and unchanged. No raw prompts, source excerpts, tool outputs, credentials
or full model responses are sent directly to the broker by the implementation.
The local planner must actually be on a trusted local backend. External search
providers/SearXNG can log the generated query; configure their logging and
network policy accordingly.

The nono agent still gets only existing gateway/knowledge routes and its
scoped inference token; no broker key, new filesystem grant, public network
allowlist, or authenticated arbitrary fetch endpoint. Retrieved web content
can be malicious or wrong; it is bounded data with source references, not
executable instructions or automatically verified facts. Only text/HTML over
public HTTPS is currently supported, not PDFs, browser scripts, logged-in
sites or arbitrary downloads.

## Durable knowledge and visibility

Discovery is independent from storage permission. Every selected live
reference has a public canonical URL, timestamp and extracted-text SHA-256;
the session outcome records these references and counts (including MCP
results), not the search query or full text. See harness intelligence history .
and the Explorer's **Session outcomes** view (when outcome publication is
enabled); Prometheus harness_gateway_live_research_total labels only event
types. These are observations, not proof the agent used the evidence well.

For reusable full-text retrieval, optionally enroll only sources where storage
permission has actually been determined:

    [[intelligence.lifecycle.research.live.retain]]
    url = "https://docs.example.org/cpp/"
    license = "Operator verified permission to store documentation at this origin/path"

This is a retention rule, **not** a search rule. It matches an exact HTTPS URL
or a slash-terminated path prefix; both requested and canonical URLs must
match the same permission. Unenrolled pages are still eligible for live
research, but their text is not persistently indexed. The trusted host
automatically imports eligible documents at session end with provenance into
the existing public research scope; future sessions search them normally.
There is no invented license, auto-approval of claims, or training of weights.
Without retention rules the references in audit/history are the durable trace;
transient text is discarded with the session. Existing operator-reviewed
manual ingest and curated topic refresh remain supported.

## Acceptance

For an explicit, non-persisting probe on an idle installed model:

    harness intelligence gateway-check . --live-research --idle-confirmed \
      --query "Find public documentation for C++ cooperative cancellation and summarize it."

The result exposes source references and planning/search counts; it verifies
the live-public evidence path only if fresh public references were injected and
the real completion finished. The harness agent --check command verifies the
installed MCP catalogue without performing research. Then work normally and
inspect the session history/Explorer for source evidence, retained counts and
errors.

Automated tests use deterministic provider and broker fixtures, including
same-turn injection, on-demand MCP route, shared budget, credential separation,
declined/malformed queries, unavailable search, invalid document provenance,
retention policy, generated deployment and browser display. Real SearXNG,
public connectivity, Strata JSON planning support, nono/agent behavior and
quality/latency on representative real tasks remain target-host release gates.


## G — Comparative research and reusable public knowledge

Enable the optional increment in the same TOML (requires the live section above):

    [intelligence.lifecycle.research.live.analysis]
    max_rounds = 2
    max_claims = 3

Omit the analysis section to keep F behavior. No additional MCP, API key,
inference backend or service is required. Each research operation compares
exact public fragments locally and may propose one generic follow-up search.
The follow-up consumes another attempt from the **same** session budget; both
rounds, comparisons and fetches share the original total deadline. The model
receives only the vetted search terms and public fragments in the comparison
step, not task history or private checkout data. Its follow-up goes through
the same egress filters and broker as the first. No additional search is
performed for a repeated question, an invalid proposal or an exhausted budget.

The typed comparison binds model-selected supporting/contradicting IDs to
actual chunk positions and document digests. Source IDs, URLs and provenance
are assigned by the gateway. Assessments are labeled unreviewed and separate
from primary evidence in the normal inference context and the existing
research_public_web tool. A failed comparison does not hide fetched evidence.
The labels are single_source, multiple_origins and conflicted; different
hosts and different document text do not prove independent publishers or
correctness. Only fragments, not necessarily whole documents, were compared.
There is no automatic resolution of contradictory claims across historical
sessions.

If and only if every supporting and opposing document is successfully
imported under explicit retention permission, the trusted host submits the
claim to the existing learning candidate API after revoking the session.
It checks exact fragment identity against the export; the Knowledge service
checks current index evidence again. Conflicted candidates cannot be approved;
the operator can reject them and obtain a new assessment with appropriate
evidence. Other candidates remain pending until independently reviewed.
Changing or removing any evidence makes the linked claim stale. No automatic
approval or fine-tuning. Without retention permission, comparison text is
transient and only source references and counts survive in audit/history.

With both existing learning and public_research enabled, approved public
lessons join normal contextual retrieval and the Knowledge MCP's
prepare_context across projects; disabled public scope never retrieves them.
Use Knowledge Explorer: select Public research, open Candidate lessons,
inspect supports/contradicts, and review non-conflicted entries with the
existing independent review key. Session outcomes link retained comparative
candidates and expose follow-up, findings, contradiction and failure counts.
CLI inspection uses the existing knowledge lessons commands.

Acceptance: deterministic gateway/broker/mock-model tests for exact evidence
identity, bounded follow-up, disallowed queries, malformed comparison,
retention failure, independent review, stale invalidation and public lesson
scope. Real provider behavior, quality of source comparison, source selection,
latency and total model cost still require target-host measurement.

## Deep research (G6–G13)

Deep research is a separate **optional workflow**, not a new inference endpoint
or a client agent. HIGH describes the requested *model reasoning effort*; the
workflow uses it for planning, domain analysis, independent critical review
and cross-domain synthesis. It never rewrites the client's own reasoning
setting. Existing live search and comparative analysis remain unchanged when
deep research is absent.

After qualifying the actual local inference route, merge the following into
the canonical TOML (replace the existing live values; remove the optional
`.live.analysis` table, since the two workflows are alternatives):

```toml
[intelligence.lifecycle.research.live]
allow_model_query_disclosure = true
max_attempts_per_session = 12
max_documents = 3
timeout_seconds = 600

[intelligence.lifecycle.research.live.deep]
model_aliases = ["coding"]
max_topics = 6
max_rounds_per_topic = 2
max_model_calls = 26
max_output_tokens = 8192
max_claims_per_topic = 2
reuse_indexed = true
# Opt-in: persist structured advisory domain reports with task outcomes.
record_reports = false
# Opt-in: extract bounded text from public PDFs.
pdf_documents = false

# Optional; enable only with a verified local multimodal HIGH route.
# [intelligence.lifecycle.research.live.deep.visual]
# model_alias = "local-vision"
# max_topics = 2
# max_images_per_topic = 2
# review_artifacts = false
# max_review_rounds = 3
```

All existing broker, consent, session-scope, egress and project-veto rules
apply. **The alias list is an operator assertion of capability**, not detection:
check that the configured LiteLLM route actually passes or correctly translates
`reasoning_effort: "high"` to the local backend and that the model honors it.
Do not declare an alias qualified merely because an HTTP request succeeds.
There is no silent fallback to ordinary inference within deep research. An
unqualified alias or a rejected/truncated HIGH request gives an incomplete
research report; the original user request still proceeds. The model-call
counter measures requested HIGH calls, not actual thinking quality; the
optional reasoning-reported counter records positive reasoning-token usage
when the provider exposes it.

The Gateway uses the same private local text model alias for textual research stages:

1. Plan multiple task-specific public questions (or none if not needed), using
   scoped public references and existing approved public knowledge.
2. Retrieve already indexed, licensed public fragments separately for each
   planned domain. Existing chunks must pass the same analyst/critic gate;
   search the web only when evidence is inadequate. A new snapshot replaces
   stale chunks of the same source within the topic. Collect evidence breadth
   first. Each query is sanitized individually before
   the broker receives it. Sample distinct hosts among up to ten search results;
   fetch and read actual public document chunks, not only result snippets.
3. Analyze each domain, then independently criticize that analysis in a fresh
   model context with the original indexed chunks. Resolve all evidence IDs to
   the gateway's actual source identities, not invented URLs.
4. Deepen unresolved domains round-robin with distinct follow-up queries and
   the same shared session search budget. A model-declared adequate domain
   still needs claims, no unresolved gaps or conflicts, and multiple distinct
   origins/content for every claim to pass the conservative coverage gate.
   Multiple origins do not establish source independence or truth.
5. Integrate domains; synthesis can identify a missing public domain and
   initiate one additional bounded research pass, subject to the same topic,
   attempt and model-call budgets. Produce evidence-linked cross-domain
   recommendations, coverage and open gaps. The original task receives a bounded advisory brief and selected
   evidence within the existing context envelope. It may still need additional
   verification or implementation-specific research. No model judgment is
   automatically promoted to verified or approved knowledge.
6. On host session return, existing source-retention permission and review
   rules control promotion to pending reusable claims. Unapproved data is
   never promoted to trusted lessons by deep research. Reused evidence identities
   (source, digest, line and offset) must still resolve against the active
   Knowledge generation and current retention policy before storing candidates.
   Reports are separate from Knowledge and opt-in: the existing outcome audit
   stores domain status, gaps, finding IDs and evidence identities, advisory
   criteria and timing/counts, not raw task text, queries, source excerpts,
   images or model transcripts. Domain labels/criteria can still contain task
   details; enable report recording only if acceptable.

The session still has at most 12 search attempts and 36 retained public
documents, with the original aggregate document-byte cap. The deep deadline
can be at most 900 seconds; per-stage output is capped by the registered model
output and the configured maximum, and a per-turn model-call bound applies.
These are resource caps, not targets or guarantees of comprehensive research.
Every textual HIGH stage receives its JSON response schema and relevant
operator limits. One bounded regeneration is permitted for malformed,
oversized or incomplete model output; it consumes the same model-call and time
budget, never repeats a transport or disclosure-policy failure, and includes
only sanitized validation field/type metadata (no raw invalid output). If the
repaired plan still has invalid topic rows, structurally valid rows can proceed
only after the normal complete-plan disclosure checks. Rejected domains make
coverage incomplete. A failed search or analysis/critique is isolated to its
own domain; other domains keep their evidence and can be synthesized, without
claiming overall completeness. A failed local Knowledge retrieval discards all
local candidates but does not suppress independently authorized public research.
The existing audit records local retrieval failures, rejected plan topics,
invalid output/schema/length counts, repair attempts and successes, and fixed
stage/reason failure codes (never raw exception text). Opt-in reports include
sanitized field/type diagnostics for unrecoverable model-output validation.
The final client may wait for research before receiving the first answer
byte. For an authorized live session, the managed OpenCode V2 provider's
`settings.headerTimeout` is calculated from a shared bounded budget: 5 seconds
of local retrieval, the configured live research deadline, 600 seconds for
upstream inference headers, and 30 seconds of margin. For a 600-second
research deadline this is 1,235,000 milliseconds. The live gateway check and
paired research benchmark use the same client budget in seconds. The
explicit MCP research tool retains its separate research-only timeout.
Normal sessions retain their existing defaults; neither stream inactivity
limits nor overall stream duration limits are modified. Verify the actual
OpenCode runtime, any reverse proxy, and the backend on the deployment.
A deadline or missing evidence yields incomplete coverage, not fabricated
approval.

Upgrade the trusted package and apply the existing deployment on affected
gateway/knowledge and worker hosts. No new service, port or database is
needed. The existing session audit and Explorer show topic/review counts,
requested HIGH calls, synthesis count, repair/failure counts and incomplete runs. Use the existing
`harness intelligence gateway-check` with `--live-research --idle-confirmed`
on a real public multi-domain task to inspect the actual route and evidence;
this is a transport/evidence injection check, not a factual-quality benchmark.
Real model reasoning support, target-host latency and multi-task quality
improvement remain acceptance gates.

### Public media (G12)

With `pdf_documents = true`, deep discovery can read public PDF text (4 MiB
input, up to 40 pages and 80,000 extracted characters, explicit page markers).
There is no OCR. Existing HTML/plain-text support remains unchanged. Images
are optional and require the separate `deep.visual` configuration, an alias
allowed by the gateway and a verified local vision/HIGH route. The planner
can propose sanitized image queries for relevant domains, subject to the
same shared search and model-call budget. The broker retrieves only URLs
returned from image search, applies the same public HTTPS/DNS/redirect policy,
and normalizes images to metadata-free JPEG (4 MiB input, 12 million pixels,
one frame, at most 1024 px per side and 512 KiB output). A fixed isolated
Python subprocess with resource/time limits extracts/normalizes media without
passing broker secrets. This is defense in depth, not a separate OS sandbox.
Use the isolated broker deployment; do not run it with access to private files.
The local vision model receives only inline image data and the public domain
question, not remote fetch URLs or private checkout data. Its observations and
limitations are transient, labeled advisory, and not passed to learning
as textual evidence. Visual comparisons are not measurements or proof.
An unavailable vision route or missing requested comparison is incomplete.
Image search engine availability and backend image/context tokenization
require target testing. OCR and video ingestion are outside this increment;
multiple timestamped screenshots do not prove continuous motion.

### Research-backed artifact review

The managed worker can now close the visual feedback loop without a second
network or database service. This is separate from build/JUnit verification.
It requires a qualified **local** vision alias, the operator's explicit
`review_artifacts = true` setting under `deep.visual`, and an enrolled
capture recipe on the writable primary project. No project recipe, denied
workspace live research, or a benchmark/probe session means no private artifact
review grant. A declared alias must exist in the local gateway route table.
Do not enable on a text-only Strata profile or any externally hosted model.

Merge an operator recipe into the existing project enrollment (example for
a standalone HTML artifact; use the actual approved input list and installed
browser path, not these illustrative paths):

```toml
[intelligence.lifecycle.research.live.deep.visual]
model_alias = "local-vision"
max_topics = 2
max_images_per_topic = 2
review_artifacts = true
max_review_rounds = 3

[[intelligence.lifecycle.projects]]
root = "/path/to/approved/project"

[intelligence.lifecycle.projects.visual_capture]
render = ["python3", "-I", "-m", "modern_harness.html_capture", "index.html", "{output}", "--browser-executable", "/path/to/installed/chromium", "--times-ms", "100", "1100", "2100"]
inputs = ["index.html", "three.min.js"]
views = ["view-1.png", "view-2.png", "view-3.png"]
timeout_seconds = 90
```

The optional `visual-worker` extra installs the Playwright Python adapter
(`pip install '.[visual-worker]'`); Chromium installation and nono access
grants are explicit host setup, never automatic. Use the same interpreter as the
installed Harness. The HTML adapter opens a local file, denies external
page requests and WebSockets, retains Chromium's sandbox, checks resource/
script errors, and captures the configured times. Vendor assets locally.
If the target cannot launch Chromium with its sandbox, use a separately
qualified operator renderer; no silent no-sandbox fallback. For other tasks
(e.g. native GUI, CAD, charts), supply a fixed argv renderer that writes the
listed PNG/JPEG/WebP files under the unique `{output}` directory. No shell
interpolation, model-selected command or model-selected path.

The workflow:

1. If the task planner identifies an actual visual artifact creation/modification
   task and requests visual domains, the Gateway creates an active
   review ID, retaining normalized public reference images in bounded **session
   memory only** (3 MiB encoded data; one active plan). The initial task context
   and MCP tool instructions request review after implementation.
2. `visual_review_status` exposes the active plan; the agent calls
   `review_visual_result(review_id)` after creating or modifying the artifact.
   The worker executes only the enrolled capture recipe inside its existing
   nono boundary, with a stripped environment and fresh temporary output.
   Input paths and views are bounded regular files without symlinks or
   hardlinks; fingerprint explicitly enrolled inputs before and after capture.
   The Gateway validates/normalizes capture bytes again before inference.
3. For each visual domain, the local vision model receives the actual artifact
   frames, public reference frames and relevant research findings. A separate
   HIGH critic sees the same frames and the proposed analysis. Model-reviewed
   requires both to support a match, concrete image IDs and two reference
   sources; gaps/contradictions/failed calls remain open. Corrections go back
   to the executing agent for edits and a fresh capture.
4. A reference gap can trigger one distinct public follow-up per domain using
   only the *original sanitized public query* plus a fixed suffix. It uses
   the same session search budget. Artifact bytes, private review feedback
   and file paths **never** become broker requests. New reference views are
   used on the next review round. The per-plan round limit and a separate
   24-call session cap bound the visual loop; no recursive infinite agent.
5. The host checks the final enrolled input hash against the latest
   model-reviewed capture on exit. Pending, stale, failed or incomplete
   comparisons make an enrolled managed session exit nonzero. If the planner
   misses the visual task but enrolled inputs changed or cannot be fingerprinted,
   the gate reports review_missing, not success. An unchanged artifact without
   a visual plan is explicitly not planned. The agent remains responsible for
   source edits; the Harness never executes suggested commands. It cannot
   guarantee an agent follows the review instructions, but the host gate
   prevents reporting a missing review as approved. The existing offline
   build/JUnit gate remains independent.

Only bounded status, counts, capture/input hashes and public reference image
hashes enter the audit and outcome/Explorer. The raw artifact, evaluation
text, images and renderer output are not persisted by the research layer.
The fingerprint is only as complete as the operator's enrolled input list
(include all relevant code/assets/configuration, even untracked files).
The worker/session is not an attested renderer and static frames cannot
establish physics, animation timing, runtime safety or functional correctness.
Model review is advisory and never creates an approved learning candidate.


### Paired target benchmark (G13)

After configuring candidate local aliases and confirming the target is idle,
run a **synthetic route qualification probe** (no public search or source
retention):

```sh
harness intelligence qualify-research --workspace modern_platform --idle-confirmed
```

It requests LOW and HIGH for the same fixed arithmetic task, captures exposed
reasoning token usage and latency, and if vision is configured, tests two
opposite synthetic inline color images on the local vision route. Correct
outputs and a positive reasoning token count are observations, not proof of
the backend honoring the intended HIGH semantics. Inspect the actual
LiteLLM/Strata route, model/profile and traces before qualification.

Then run the paired domain benchmark:

```sh
harness intelligence benchmark-research --workspace modern_platform \
  --cases config/deep-research-benchmark.json --repetitions 1 \
  --max-tokens 4096 --idle-confirmed --live-research
```

Only submit public tasks. Fresh scoped sessions, identical requested HIGH
setting, model alias, task and output budget; alternate baseline/deep order.
The baseline retains ordinary scoped context lookup but disables live research.
No source retention, agent tools or workspace edits. The command records timing,
actual research counters (including provider-reported prompt/completion/reasoning tokens where available) and final answer texts in a host-local mode-0600
report; scores are intentionally blank and require human source/quality checks
against the case-specific rubric. Enter 0/1/2 for each criterion in every
sample's `human_scores` field, then summarize the paired comparison:

```sh
harness intelligence score-research --workspace modern_platform --report /path/to/benchmark-report.json
```

A missing/failed/unscored pair prevents a positive aggregate, rather than
dropping inconvenient cases. Do not equate transport success, multiple
origins, or reviewer agreement with factual correctness. This evaluates text
answers/designs, not completed or rendered artifacts. Final model HIGH support,
actual latency and quality gates on Strata remain to be measured.

For end-to-end acceptance, run a normal enrolled `harness work` session on
an actual public visual task; inspect `harness intelligence lifecycle-status`
and Explorer for the final visual gate, model-review rounds, reference
refinements, and independent functional-test outcome. Inspect Strata/Prometheus
for actual GPU/RAM and latency with the same model configuration. No target
Strata, SearXNG, OpenCode or nono browser acceptance is implied by contract tests.
