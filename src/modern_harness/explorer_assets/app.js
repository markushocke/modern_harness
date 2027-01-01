"use strict";
const $ = id => document.getElementById(id);
const pageSize = 25;
const state = { key: "", project: null, scope: "", view: "sources", sourceOffset: 0, fragmentOffset: 0, noteOffset: 0, lessonOffset: 0, outcomeOffset: 0,
  selected: null, request: null, generation: 0 };
function el(tag, text, cls) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (cls) node.className = cls;
  return node;
}
function notice(text = "", error = false) {
  $("notice").textContent = text;
  $("notice").classList.toggle("error", error);
}
function format(value) { return Number(value).toLocaleString(); }
function date(value) { return value ? new Date(value).toLocaleString() : "Not recorded (legacy)"; }
function empty(container, message) { container.replaceChildren(el("p", message)); }
function pagination(prefix, total, offset) {
  $(prefix + "-page").textContent = total ? `${format(offset + 1)}–${format(Math.min(offset + pageSize, total))} of ${format(total)}` : "0 results";
  $(prefix + "-prev").disabled = offset === 0;
  $(prefix + "-next").disabled = offset + pageSize >= total;
}
function reset() {
  state.generation++;
  state.request?.abort();
  state.request = null;
  state.key = "";
  state.project = null;
  $("review-key").parentElement.hidden = false;
  state.scope = "";
  state.selected = null;
  state.sourceOffset = state.fragmentOffset = state.noteOffset = state.lessonOffset = state.outcomeOffset = 0;
  state.view = "sources";
  $("key").value = "";
  $("workspace").hidden = true;
  $("logout").hidden = true;
  $("login").hidden = false;
  $("connection").textContent = "Not connected";
  $("scope").replaceChildren(new Option("All checkouts", ""));
  $("scope").value = "";
  for (const id of ["sources", "fragments", "notes", "lessons", "outcomes", "search-results", "provenance"]) $(id).replaceChildren();
  $("query").value = "";
  $("note-query").value = "";
  $("review-key").value = "";
  $("search-meta").textContent = "";
  selectView("sources");
  clearDetail();
}
async function api(path, options = {}) {
  const generation = state.generation;
  const response = await fetch(path, {
    ...options, signal: state.request?.signal, cache: "no-store",
    headers: {"Authorization": "Bearer " + state.key, "Content-Type": "application/json", ...options.headers},
  });
  if (generation !== state.generation) throw new DOMException("Stale response", "AbortError");
  if (response.status === 401) {
    reset();
    throw new Error("Authentication failed. Enter the server API key.");
  }
  if (!response.ok) throw new Error("Request failed: HTTP " + response.status);
  const data = await response.json();
  if (generation !== state.generation) throw new DOMException("Stale response", "AbortError");
  return data;
}
function params(values) { return new URLSearchParams(Object.entries(values).filter(([,v]) => v !== null && v !== undefined)).toString(); }
function scoped() { return state.scope ? { repository_id: state.scope } : {}; }
async function action(work) {
  state.request?.abort();
  state.request = new AbortController();
  const generation = ++state.generation;
  notice();
  try { await work(); }
  catch (error) {
    if (error.name !== "AbortError" && (generation === state.generation || !state.key)) notice(error.message, true);
  }
}
async function statistics() {
  const data = await api("/knowledge/statistics");
  $("groups").textContent = format(data.repositories.length);
  $("source-count").textContent = format(data.sources);
  $("fragment-count").textContent = format(data.fragments);
  $("note-count").textContent = format(data.notes);
  $("collection").textContent = data.collection;
  const choices = data.repositories.map(r => {
    const option = new Option(r.name + (r.root ? " — " + r.root + " [" + r.repository_id.slice(0,8) + "]" : ""), r.repository_id);
    return option;
  });
  // Notes may exist in a scope with no indexed files; all-notes view remains available.
  $("scope").replaceChildren(new Option("All checkouts", ""), ...choices);
  if (![...$("scope").options].some(o => o.value === state.scope)) state.scope = "";
  $("scope").value = state.scope;
}
function clearDetail() {
  state.selected = null;
  state.fragmentOffset = 0;
  $("detail-title").textContent = "Stored fragments";
  $("detail-meta").textContent = "Select a source to inspect its persisted text.";
  $("provenance").replaceChildren();
  $("fragments").replaceChildren();
  $("fragment-pagination").hidden = true;
  $("remove-source").hidden = true;
}
async function sources() {
  const data = await api("/knowledge/sources?" + params({...scoped(), offset: state.sourceOffset, limit: pageSize}));
  const container = $("sources");
  container.replaceChildren();
  $("sources-meta").textContent = format(data.total) + " stored sources";
  if (!data.items.length) empty(container, "No sources for this selection.");
  for (const source of data.items) {
    const button = el("button", source.relative_path, "source");
    if (state.selected?.source === source.source && state.selected?.repository_id === source.repository_id) button.classList.add("active");
    button.append(el("small", `${source.repository_name} · ${format(source.fragments)} fragments`));
    button.onclick = () => action(async () => {
      state.selected = source;
      state.fragmentOffset = 0;
      for (const child of container.children) child.classList.remove("active");
      button.classList.add("active");
      await fragments();
    });
    container.append(button);
  }
  pagination("sources", data.total, state.sourceOffset);
}
function fragment(row, search = false) {
  const box = el("article", undefined, "fragment");
  const title = el("header", (search ? (row.relative_path || row.source) + " · " : "") +
    "Line " + row.line + (row.offset ? " · offset " + row.offset : "") +
    (row.score !== undefined ? " · rank score " + Number(row.score).toFixed(4) : ""));
  if (search) {
    const open = el("button", "Inspect source");
    open.onclick = () => action(async () => {
      selectView("sources");
      state.selected = {...row, repository_id: row.repository_id || "legacy", relative_path: row.relative_path || row.source};
      state.fragmentOffset = 0;
      await sources();
      await fragments();
    });
    title.append(open);
  }
  box.append(title, el("pre", row.text));
  return box;
}
async function fragments() {
  if (!state.selected) return;
  const source = state.selected;
  const data = await api("/knowledge/inspect", {method:"POST", body:JSON.stringify({
    source: source.source, repository_id: source.repository_id, offset: state.fragmentOffset, limit: pageSize})});
  $("detail-title").textContent = source.relative_path;
  $("detail-meta").textContent = format(data.total) + " stored fragments";
  const provenance = $("provenance");
  provenance.replaceChildren();
  for (const [label, value] of [["Checkout", source.repository_id], ["Original path", source.source],
    ["Indexed", date(data.items[0]?.indexed_at)], ["Content hash", data.items[0]?.digest || "Not recorded"]]) {
    provenance.append(el("dt", label), el("dd", value));
  }
  const publicSource = data.items[0]?.public_source;
  if (publicSource) {
    for (const [label, value] of [["Public URL", publicSource.canonical_url],
      ["Retrieved", date(publicSource.retrieved_at)], ["License review", publicSource.license_note],
      ["Original bytes hash", publicSource.raw_sha256], ["Extracted text hash", publicSource.text_sha256],
      ["Truncated", String(publicSource.truncated)]]) {
      provenance.append(el("dt", label), el("dd", value));
    }
  }
  $("fragments").replaceChildren(...data.items.map(row => fragment(row)));
  if (!data.items.length) empty($("fragments"), "No stored fragments.");
  $("fragment-pagination").hidden = false;
  $("remove-source").hidden = !!state.project;
  pagination("fragments", data.total, state.fragmentOffset);
}
async function search() {
  const query = $("query").value.trim();
  if (!query) { empty($("search-results"), "Enter a search term."); return; }
  const mode = $("mode").value;
  const data = await api("/knowledge/" + mode, {method: "POST", body: JSON.stringify({
    ...scoped(), [mode === "search" ? "query" : "symbol"]: query, limit: 20})});
  $("search-meta").textContent = data.length + " results · " + (mode === "search" ? "dense + BM25 rank fusion; score is a rank score, not confidence" : "case-sensitive lexical lookup");
  $("search-results").replaceChildren(...data.map(row => fragment(row, true)));
  if (!data.length) empty($("search-results"), "No matches.");
}
async function notes() {
  const data = await api("/memory/search?" + params({
    scope: state.scope || undefined, query: $("note-query").value, offset: state.noteOffset, limit: pageSize}));
  $("notes-meta").textContent = format(data.total) + " saved notes";
  const items = data.items.map(note => {
    const box = el("article", undefined, "note");
    const header = el("header", note.scope + " · " + date(note.created_at));
    const remove = el("button", "Delete note", "danger");
    remove.onclick = () => {
      if (!confirm("Permanently delete this saved note?")) return;
      action(async () => {
        await api("/memory/" + encodeURIComponent(note.id), {method:"DELETE"});
        state.noteOffset = 0;
        await statistics();
        await notes();
        notice("Note deleted.");
      });
    };
    if (!state.project) header.append(remove);
    box.append(header, el("pre", note.note));
    return box;
  });
  $("notes").replaceChildren(...items);
  if (!items.length) empty($("notes"), "No saved notes for this selection.");
  pagination("notes", data.total, state.noteOffset);
}
async function lessons() {
  const data = await api("/learning/candidates?" + params({...scoped(), offset: state.lessonOffset, limit: pageSize}));
  $("lessons-meta").textContent = format(data.total) + " candidate lessons";
  const items = data.items.map(lesson => {
    const box = el("article", undefined, "note");
    const header = el("header", lesson.status.toUpperCase() + " · " + lesson.kind + " · " + lesson.model + " · " + date(lesson.created_at));
    const controls = lesson.status === "pending" ? (lesson.assessment === "conflicted" ? ["rejected"] : ["approved", "rejected"]) : lesson.status === "approved" ? ["rejected"] : [];
    for (const decision of state.project ? [] : controls) {
      const button = el("button", decision === "approved" ? "Approve" : "Reject / revoke");
      button.onclick = () => {
        if (!confirm("Mark this candidate " + decision + "?")) return;
        action(async () => {
          const reviewKey = $("review-key").value;
          $("review-key").value = "";
          if (!reviewKey) throw new Error("Enter the independent operator review key.");
          await api("/learning/candidates/" + encodeURIComponent(lesson.id) + "/review",
                    {method:"POST", headers:{"X-Harness-Review-Key":reviewKey}, body:JSON.stringify({decision})});
          await lessons();
          notice("Candidate " + decision + ".");
        });
      };
      header.append(button);
    }
    const evidence = el("ul");
    for (const row of lesson.evidence) {
      const item = el("li", (row.relation ? row.relation.toUpperCase() + " · " : "") + row.source + ":" + row.line + " · offset " + row.offset + " · digest " + row.digest);
      const inspect = el("button", "Inspect current stored source");
      inspect.onclick = () => action(async () => {
        selectView("sources");
        state.scope = lesson.repository_id;
        state.sourceOffset = 0;
        $("scope").value = state.scope;
        state.selected = {source: row.source, relative_path: row.source, repository_id: lesson.repository_id, digest: row.digest};
        state.fragmentOffset = 0;
        await sources();
        await fragments();
      });
      item.append(inspect);
      evidence.append(item);
    }
    box.append(header, el("pre", lesson.claim));
    if (lesson.assessment) {
      const description = {single_source: "Single-source assessment",
        multiple_origins: "Multiple origins (independence not verified)",
        conflicted: "Contradictory evidence — approval blocked"}[lesson.assessment];
      box.append(el("p", description));
      const q = lesson.evidence_quality;
      if (q) box.append(el("p", q.sources + " sources · " + q.origins + " origins · " +
        q.distinct_digests + " distinct document digests · " + q.supports + " supporting · " +
        q.contradicts + " opposing · " + q.qualifies + " qualifying"));
      if (lesson.resolution) box.append(el("p", "Operator resolution of #" + lesson.resolution.previous_id +
        ": " + lesson.resolution.rationale));
    }
    box.append(el("p", "Knowledge scope: " + lesson.repository_id), evidence);
    if (!state.project && lesson.status === "pending" && lesson.assessment === "conflicted") {
      const details = el("details", undefined, "resolution");
      details.append(el("summary", "Resolve contradictory evidence"));
      const form = el("form");
      const claimLabel = el("label", "Revised claim");
      const claim = el("textarea");
      claim.value = lesson.claim;
      claim.required = true;
      claim.maxLength = 4000;
      claimLabel.append(claim);
      const rationaleLabel = el("label", "Reason for this correction");
      const rationale = el("textarea");
      rationale.required = true;
      rationale.minLength = 10;
      rationale.maxLength = 2000;
      rationaleLabel.append(rationale);
      form.append(claimLabel, rationaleLabel);
      const relations = lesson.evidence.map(row => {
        const label = el("label", row.source + ":" + row.line + " (" + row.relation + ")");
        const select = el("select");
        select.append(new Option("Select relation to revised claim", ""),
          new Option("Supports", "supports"), new Option("Qualifies", "qualifies"));
        select.required = true;
        label.append(select);
        form.append(label);
        return select;
      });
      const submit = el("button", "Create pending revision");
      submit.type = "submit";
      form.append(submit);
      form.onsubmit = event => {
        event.preventDefault();
        if (!confirm("Reject the original claim and submit a new pending revision?")) return;
        action(async () => {
          const reviewKey = $("review-key").value;
          $("review-key").value = "";
          if (!reviewKey) throw new Error("Enter the independent operator review key.");
          const body = {claim: claim.value, rationale: rationale.value,
            evidence: lesson.evidence.map((row, i) => ({source: row.source, line: row.line,
              offset: row.offset, digest: row.digest, relation: relations[i].value}))};
          const result = await api("/learning/candidates/" + encodeURIComponent(lesson.id) + "/resolve",
            {method:"POST", headers:{"X-Harness-Review-Key":reviewKey}, body:JSON.stringify(body)});
          if (!result.transitioned) throw new Error("The candidate cannot be resolved in its current state.");
          await lessons();
          notice("Pending revision #" + result.id + " created; separate approval required.");
        });
      };
      details.append(form);
      box.append(details);
    }
    return box;
  });
  $("lessons").replaceChildren(...items);
  if (!items.length) empty($("lessons"), "No candidate lessons for this selection.");
  pagination("lessons", data.total, state.lessonOffset);
}
async function outcomes() {
  const data = await api("/intelligence/outcomes?" + params({...scoped(), offset: state.outcomeOffset, limit: pageSize}));
  const summary = data.recent_summary;
  $("outcomes-meta").textContent = format(data.total) + " stored sessions · latest " + format(summary.sessions) +
    ": " + format(summary.verified_sessions) + " verified, " + format(summary.failed_verifications) + " failed/stale, " +
    format(summary.unknown_verifications) + " not verified · " + format(summary.enriched_requests) +
    " enriched requests · " + format(summary.distinct_injected_lessons) + " distinct injected lessons";
  const items = data.items.map(item => {
    const box = el("article", undefined, "note");
    const gateway = item.gateway;
    box.append(el("header", date(item.completed_at) + " · " + item.state + " · verification: " + item.verification),
      el("p", "Session " + item.session_id + " · primary " + item.primary),
      el("p", "Exit " + item.exit_code + (item.changes_observed ? " · changed sources " + item.changed_sources + " · removed " + item.removed_sources : " · source changes unavailable")),
      el("p", gateway ? "Gateway: " + (gateway.decisions.enriched || 0) + " enriched / " +
        (gateway.decisions.cached || 0) + " cached / " + gateway.transport_failures +
        " transport failures; " + gateway.injected_items + " reference injections" : "No scoped gateway audit captured"));
    if (gateway && Object.keys(gateway.live_research || {}).length) {
      const live = gateway.live_research;
      box.append(el("p", "Live web research: " + (live.planned || 0) + " plans · " +
        (live.searches || 0) + " searches · " + (live.documents || 0) + " fetched · " +
        (live.retained || 0) + " retained · " + (live.tool_results || 0) + " tool results · " +
        (live.denied || 0) + " denied · " +
        ((live.failed || 0) + (live.fetch_failures || 0) + (live.retention_failures || 0)) + " failures"));
    }
    if (gateway && (gateway.live_research || {}).analysis_attempts) {
      const live = gateway.live_research;
      box.append(el("p", "Source comparison: " + (live.followup_searches || 0) + " follow-up searches · " +
        (live.findings || 0) + " findings · " + (live.conflicted || 0) + " conflicted · " +
        (live.retained_findings || 0) + " retained · " +
        ((live.analysis_failures || 0) + (live.finding_retention_failures || 0)) + " failures"));
    }
    if (gateway && ((gateway.live_research || {}).deep_planned || (gateway.live_research || {}).deep_incomplete)) {
      const live = gateway.live_research;
      box.append(el("p", "Deep research: " + (live.deep_topics || 0) + " domains · " +
        (live.deep_topic_reviewed || 0) + " model-reviewed · " +
        ((live.deep_topic_incomplete || 0) + (live.deep_topic_unresearched || 0)) + " unresolved · " +
        (live.deep_model_calls || 0) + " HIGH requests · " + (live.deep_syntheses || 0) + " syntheses · " +
        (live.deep_incomplete || 0) + " incomplete runs · " +
        (live.deep_indexed_reviewed || 0) + " domains covered from indexed knowledge"));
      if (live.deep_repair_attempts || live.deep_stage_failures || live.deep_plan_topics_rejected || live.local_retrieval_failures) {
        box.append(el("p", "Research resilience: " + (live.deep_repair_successes || 0) + " / " +
          (live.deep_repair_attempts || 0) + " repairs succeeded · " + (live.deep_plan_topics_rejected || 0) +
          " rejected domains · " + (live.deep_stage_failures || 0) + " stage failures · " +
          (live.local_retrieval_failures || 0) + " local retrieval failures"));
      }
    }
    if (item.visual_gate && item.visual_gate !== "not_run") box.append(el("p", "Final visual gate: " + item.visual_gate));
    if (gateway && gateway.artifact_review) {
      const review = gateway.artifact_review;
      box.append(el("p", "Visual artifact review: " + review.status + " · " +
        review.domains + " domains · " + review.round + " rounds. Model assessment, not functional verification."));
    }
    if (gateway) for (const report of (gateway.deep_reports || [])) {
      const section = el("details");
      section.append(el("summary", "Research report · " + report.status + " · " +
        report.topics.length + " domains · " + report.web_searches + " web searches · " +
        (report.elapsed_ms / 1000).toFixed(1) + " s"));
      section.append(el("p", "Advisory model assessment, not verified or approved knowledge."));
      if (report.reason) section.append(el("p", report.reason));
      for (const topic of report.topics) {
        section.append(el("h4", topic.question), el("p", topic.status + " · " +
          topic.indexed_fragments + " indexed fragments · " + topic.web_rounds + " web rounds" +
          (topic.visual_status && topic.visual_status !== "not_requested" ? " · visual: " + topic.visual_status : "")));
        for (const gap of topic.gaps) section.append(el("p", "Open gap: " + gap));
        const sources = el("ul");
        for (const finding of topic.findings) for (const source of finding.evidence) {
          sources.append(el("li", finding.assessment + " · " + source.relation + " · " +
            source.source + ":" + source.line + " · " + source.digest));
        }
        section.append(sources);
      }
      for (const criterion of report.criteria) section.append(el("p", "Criterion: " + criterion.text));
      for (const gap of report.unresolved) section.append(el("p", "Unresolved: " + gap));
      box.append(section);
    }
    if (gateway && gateway.deep_reports_truncated) box.append(el("p", "Research report history was bounded."));
    if (item.session_memory) {
      const m = item.session_memory;
      box.append(el("p", "Local session memory: " + m.status + " · " + m.sessions + " sessions · " +
        m.new_turns + " new turns · " + m.edited_sessions + " edited sessions not re-indexed" + (m.truncated ? " · bounded/truncated" : "")));
    }
    const proof = el("ul");
    if (gateway) for (const ref of (gateway.live_references || [])) {
      proof.append(el("li", "Live public reference · " + ref.source + " · " + date(ref.retrieved_at) + " · " + ref.digest));
    }
    for (const evidence of item.test_evidence) {
      proof.append(el("li", "Checkout " + evidence.repository_id + " · " + evidence.tests + " tests · snapshot " +
        evidence.snapshot + " · JUnit SHA-256 " + evidence.junit_sha256));
    }
    function lessonLink(ref, label) {
      const row = el("li", label + " #" + ref.lesson_id + (ref.repository_id ? " · " + ref.repository_id : "") + " ");
      const button = el("button", "Inspect lesson");
      const details = el("div");
      button.onclick = () => action(async () => {
        const lesson = await api("/learning/candidates/" + encodeURIComponent(ref.lesson_id));
        if (ref.repository_id && lesson.repository_id !== ref.repository_id) throw new Error("Lesson scope mismatch.");
        if (!ref.repository_id && !lesson.assessment) throw new Error("Expected public comparative assessment.");
        details.replaceChildren(el("p", "Current review status: " + lesson.status), el("pre", lesson.claim));
        const citations = el("ul");
        for (const entry of lesson.evidence) citations.append(el("li", (entry.relation ? entry.relation.toUpperCase() + " · " : "") + entry.source + ":" + entry.line + " · " + entry.digest));
        details.append(citations);
      });
      row.append(button, details);
      proof.append(row);
    }
    for (const ref of item.candidates) lessonLink(ref, "Candidate lesson");
    if (gateway) for (const ref of gateway.lesson_references) lessonLink(ref, "Injected lesson");
    if (gateway) for (const id of (gateway.public_candidates || [])) lessonLink({lesson_id: id}, "Public research candidate");
    box.append(proof);
    return box;
  });
  $("outcomes").replaceChildren(...items);
  if (!items.length) empty($("outcomes"), "No published session outcomes. Enable publish_outcomes on a trusted lifecycle host.");
  pagination("outcomes", data.total, state.outcomeOffset);
}
function selectView(view) {
  state.view = view;
  for (const name of ["sources", "search", "notes", "lessons", "outcomes"]) {
    $(name + "-view").hidden = view !== name;
    $("tab-" + name).classList.toggle("selected", view === name);
    $("tab-" + name).setAttribute("aria-pressed", String(view === name));
  }
}
async function currentView() {
  if (state.view === "sources") { await sources(); if (state.selected) await fragments(); }
  else if (state.view === "notes") await notes();
  else if (state.view === "lessons") await lessons();
  else if (state.view === "outcomes") await outcomes();
  else if ($("query").value.trim()) await search();
}
$("login-form").onsubmit = event => {
  event.preventDefault();
  state.key = $("key").value;
  $("key").value = "";
  action(async () => {
    if (state.key.startsWith("mh-project-")) {
      const project = await api("/internal/projects/scope");
      if (!project.read_only) {
        reset();
        throw new Error("Request an Explorer read-only key using harness project explorer NAME.");
      }
      state.project = project;
      $("review-key").parentElement.hidden = true;
    }
    await statistics();
    $("login").hidden = true;
    $("logout").hidden = false;
    $("workspace").hidden = false;
    $("connection").textContent = state.project ? "Project " + state.project.project_id.slice(0,8) + " · generation " + state.project.generation + " · read-only" : "Legacy knowledge";
    await sources();
  });
};
$("logout").onclick = () => {
  const key = state.project ? state.key : "";
  reset(); notice("Disconnected.");
  if (key) fetch("/internal/projects/session", {method:"DELETE", headers:{Authorization:"Bearer "+key}, cache:"no-store"}).catch(() => {});
};
$("scope").onchange = () => action(async () => {
  state.scope = $("scope").value;
  state.sourceOffset = state.noteOffset = state.lessonOffset = state.outcomeOffset = 0;
  clearDetail();
  await currentView();
});
$("refresh").onclick = () => action(async () => { state.sourceOffset = state.noteOffset = state.lessonOffset = state.outcomeOffset = 0; await statistics(); await currentView(); });
for (const name of ["sources", "search", "notes", "lessons", "outcomes"]) $("tab-" + name).onclick = () => action(async () => { selectView(name); await currentView(); });
$("search-form").onsubmit = e => { e.preventDefault(); action(search); };
$("note-form").onsubmit = e => { e.preventDefault(); state.noteOffset = 0; action(notes); };
for (const [prefix, field, loader] of [["sources", "sourceOffset", sources], ["fragments", "fragmentOffset", fragments], ["notes", "noteOffset", notes], ["lessons", "lessonOffset", lessons], ["outcomes", "outcomeOffset", outcomes]]) {
  $(prefix + "-prev").onclick = () => action(async () => { state[field] = Math.max(0, state[field] - pageSize); await loader(); });
  $(prefix + "-next").onclick = () => action(async () => { state[field] += pageSize; await loader(); });
}
$("remove-source").onclick = () => {
  const source = state.selected;
  if (!source || !confirm("Remove this source from the current index? The original file is unchanged. An enrolled checkout sync can restore it automatically.")) return;
  action(async () => {
    const result = await api("/knowledge/remove-source", {method:"POST",body:JSON.stringify({source:source.source, repository_id:source.repository_id})});
    clearDetail(); state.sourceOffset = 0;
    await statistics(); await sources();
    notice("Removed " + result.removed_fragments + " fragments. A later checkout sync can restore tracked sources.");
  });
};
