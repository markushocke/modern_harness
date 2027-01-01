"""Small host-observed session reports, stored separately from candidate claims.

No prompts, responses, file paths, commands or raw JUnit data. A successful
verification is an observation about one tracked snapshot, not proof of a
lesson's correctness or evidence that retrieval caused a successful outcome.
"""
from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator
from .contracts import PUBLIC_RESEARCH_ID
from .research_reports import DeepResearchReport
from .artifact_review import ReviewReceipt



class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class LessonRef(Strict):
    repository_id: UUID
    lesson_id: int = Field(ge=1)


class LiveReference(Strict):
    source: str = Field(max_length=2048)
    digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    retrieved_at: datetime

    @model_validator(mode="after")
    def public_only(self):
        from urllib.parse import urlsplit
        from .research import public_url
        public_url(self.source)
        if urlsplit(self.source).query or self.retrieved_at.utcoffset() is None:
            raise ValueError("Invalid live public reference")
        return self


class GatewayAudit(Strict):
    decisions: dict[Literal["enriched", "cached", "no_context", "retrieval_error", "budget",
                            "unsupported", "already_present", "continuation"], int] = Field(default_factory=dict)
    injected_items: int = Field(default=0, ge=0)
    completed_2xx: int = Field(default=0, ge=0)
    transport_failures: int = Field(default=0, ge=0)
    lesson_references: tuple[LessonRef, ...] = Field(default=(), max_length=128)
    lesson_references_truncated: bool = False
    public_candidates: tuple[int, ...] = Field(default=(), max_length=48)
    live_references: tuple[LiveReference, ...] = Field(default=(), max_length=36)
    deep_reports: tuple[DeepResearchReport, ...] = Field(default=(), max_length=8)
    deep_reports_truncated: bool = False
    artifact_review: ReviewReceipt | None = None
    live_research: dict[Literal["planned", "no_gap", "searches", "documents", "denied", "failed",
                                "fetch_failures", "fetch_attempts", "fetch_duplicate", "fetch_irrelevant", "fetch_unretained", "usable_documents", "busy", "retained", "retention_failures", "tool_requests", "tool_results", "empty_result",
                                "analysis_attempts", "analysis_failures", "followup_searches", "findings",
                                "single_source", "multiple_origins", "conflicted", "retained_findings", "finding_retention_failures",
                                "deep_model_calls", "deep_reasoning_reported", "deep_prompt_tokens", "deep_completion_tokens", "deep_reasoning_tokens", "deep_planned", "deep_topics", "deep_critic_reviews", "deep_syntheses",
                                "deep_unqualified_model", "deep_no_gap", "deep_stage_failures", "deep_budget_exhausted",
                                "deep_repair_attempts", "deep_repair_successes", "deep_invalid_schema", "deep_invalid_output", "deep_invalid_length",
                                "deep_plan_topics_rejected", "deep_plan_failures", "deep_analysis_failures",
                                "deep_critique_failures", "deep_synthesis_failures", "deep_search_failures", "deep_lookup_failures",
                                "local_retrieval_failures",
                                "deep_stage_budget_failures", "deep_stage_schema_failures", "deep_stage_output_failures",
                                "deep_stage_validation_failures", "deep_stage_timeout_failures", "deep_stage_transport_failures",
                                "deep_stage_internal_failures",
                                "deep_reviewed", "deep_incomplete", "deep_topic_reviewed", "deep_topic_incomplete",
                                "deep_topic_unresearched", "deep_finding_single_source", "deep_finding_multiple_origins",
                                "deep_finding_conflicted", "deep_followup_searches", "deep_followup_topics",
                                "deep_indexed_queries", "deep_indexed_fragments", "deep_indexed_reviewed",
                                "deep_indexed_failures", "deep_report_failures", "deep_pdf_documents",
                                "deep_visual_searches", "deep_visual_images", "deep_visual_calls",
                                "deep_visual_compared", "deep_visual_incomplete", "deep_visual_fetch_failures",
                                "deep_visual_failures", "artifact_planned", "artifact_review_rounds",
                                "artifact_review_calls", "artifact_reasoning_reported", "artifact_prompt_tokens", "artifact_completion_tokens", "artifact_reasoning_tokens", "artifact_followup_searches",
                                "artifact_review_failures", "artifact_model_reviewed", "artifact_changes_requested",
                                "artifact_incomplete"], int] = Field(default_factory=dict)

    @model_validator(mode="after")
    def counts(self):
        if any(type(n) is not int or n < 0 or n > 10**9 for n in (*self.decisions.values(), *self.live_research.values())):
            raise ValueError("Invalid request count")
        if any(i < 1 for i in self.public_candidates) or len(set(self.public_candidates)) != len(self.public_candidates):
            raise ValueError("Invalid public candidate identifiers")
        if len({(x.source, x.digest) for x in self.live_references}) != len(self.live_references):
            raise ValueError("Duplicate live references")
        if len({x.id for x in self.deep_reports}) != len(self.deep_reports):
            raise ValueError("Duplicate research report")
        if len(set((x.repository_id, x.lesson_id) for x in self.lesson_references)) != len(self.lesson_references):
            raise ValueError("Duplicate lesson references")
        return self


class VerificationEvidence(Strict):
    repository_id: UUID
    snapshot: str = Field(pattern=r"^[a-f0-9]{64}$")
    spec_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    junit_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    tests: int = Field(gt=0)


class SessionMemoryObservation(Strict):
    status: Literal["ok", "partial", "failed"]
    sessions: int = Field(ge=0, le=100)
    new_turns: int = Field(ge=0, le=200000)
    edited_sessions: int = Field(ge=0, le=100)
    truncated: bool


class Outcome(Strict):
    session_id: UUID
    primary: UUID
    repositories: tuple[UUID, ...] = Field(min_length=1, max_length=8)
    completed_at: datetime
    state: Literal["completed", "interrupted", "failed"]
    exit_code: int
    changes_observed: bool = True
    changed_sources: int = Field(ge=0)
    removed_sources: int = Field(ge=0)
    verification: Literal["not_run", "passed", "failed", "changed", "unavailable"]
    visual_gate: Literal["not_run", "not_planned", "pending", "incomplete", "changes_requested",
                         "model_reviewed", "stale_capture", "review_missing", "unavailable"] = "not_run"
    test_evidence: tuple[VerificationEvidence, ...] = Field(default=(), max_length=8)
    candidates: tuple[LessonRef, ...] = Field(default=(), max_length=30)
    gateway: GatewayAudit | None = None
    session_memory: SessionMemoryObservation | None = None

    @model_validator(mode="after")
    def coherent(self):
        scopes = set(self.repositories)
        if self.primary not in scopes or len(scopes) != len(self.repositories):
            raise ValueError("Invalid outcome repository scope")
        if self.completed_at.utcoffset() is None:
            raise ValueError("Outcome requires a timezone")
        refs = (*self.candidates, *self.test_evidence)
        if any(x.repository_id not in scopes for x in refs):
            raise ValueError("Outcome contains a reference outside its workspace")
        if self.gateway and any(x.repository_id not in scopes and str(x.repository_id) != PUBLIC_RESEARCH_ID
                                for x in self.gateway.lesson_references):
            raise ValueError("Gateway lesson outside workspace or public research scope")
        if len({x.repository_id for x in self.test_evidence}) != len(self.test_evidence):
            raise ValueError("Duplicate verification scope")
        if self.visual_gate == "model_reviewed" and (not self.gateway or not self.gateway.artifact_review
                                                     or self.gateway.artifact_review.status != "model_reviewed"):
            raise ValueError("Visual gate lacks model-reviewed capture receipt")
        if self.verification == "passed":
            if not self.test_evidence or self.primary not in {x.repository_id for x in self.test_evidence}:
                raise ValueError("Passed verification requires evidence from the primary owner")
            if len({x.snapshot for x in self.test_evidence}) != 1:
                raise ValueError("Verified owners must describe the same workspace snapshot")
        elif self.test_evidence:
            raise ValueError("Non-passing session cannot carry passing snapshot evidence")
        if len(set((x.repository_id, x.lesson_id) for x in self.candidates)) != len(self.candidates):
            raise ValueError("Duplicate candidate references")
        return self


def table(db):
    db.execute("""CREATE TABLE IF NOT EXISTS session_outcomes(
        session_id TEXT PRIMARY KEY, completed_at TEXT NOT NULL, record TEXT NOT NULL
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS session_outcome_scopes(
        session_id TEXT NOT NULL, repository_id TEXT NOT NULL,
        PRIMARY KEY(session_id,repository_id)
    )""")
    db.execute("CREATE INDEX IF NOT EXISTS outcome_scope ON session_outcome_scopes(repository_id,session_id)")


def record(outcome):
    """Only invoked by the independent operator-authorized endpoint."""
    from .memory import memory_db
    from .learning import table as lessons_table
    data = outcome.model_dump_json()
    session = str(outcome.session_id)
    with memory_db() as db:
        table(db)
        lessons_table(db)
        old = db.execute("SELECT record FROM session_outcomes WHERE session_id=?", (session,)).fetchone()
        if old:
            if Outcome.model_validate_json(old[0]) != outcome:
                raise ValueError("Session outcome is immutable")
            return {"session_id": session, "duplicate": True}
        # Reference only existing lessons in the actual scope. A historical
        # injection is not retroactively erased when its evidence later changes.
        refs = (*outcome.candidates, *(outcome.gateway.lesson_references if outcome.gateway else ()))
        for ref in refs:
            row = db.execute("SELECT repository_id FROM lessons WHERE id=?", (ref.lesson_id,)).fetchone()
            if row is None or row[0] != str(ref.repository_id):
                raise ValueError("Unknown or cross-scope lesson reference")
        if outcome.gateway:
            for candidate_id in outcome.gateway.public_candidates:
                row = db.execute("SELECT repository_id FROM lessons WHERE id=?", (candidate_id,)).fetchone()
                if row is None or row[0] != PUBLIC_RESEARCH_ID:
                    raise ValueError("Unknown or nonpublic research candidate")
        db.execute("INSERT INTO session_outcomes VALUES(?,?,?)",
                   (session, outcome.completed_at.isoformat(), data))
        db.executemany("INSERT INTO session_outcome_scopes VALUES(?,?)",
                       [(session, str(rid)) for rid in outcome.repositories])
    return {"session_id": session, "duplicate": False}


def summarize(items):
    result = {"sessions": len(items), "verified_sessions": 0, "failed_verifications": 0,
              "unknown_verifications": 0, "observed_gateway_sessions": 0,
              "enriched_requests": 0, "cached_requests": 0, "retrieval_errors": 0,
              "candidate_references": 0, "distinct_injected_lessons": 0}
    reused = set()
    for item in items:
        result["verified_sessions"] += item.verification == "passed"
        result["failed_verifications"] += item.verification in ("failed", "changed")
        result["unknown_verifications"] += item.verification in ("not_run", "unavailable")
        result["candidate_references"] += len(item.candidates)
        if item.gateway:
            result["observed_gateway_sessions"] += 1
            for n, k in (("enriched_requests", "enriched"), ("cached_requests", "cached"),
                         ("retrieval_errors", "retrieval_error")):
                result[n] += item.gateway.decisions.get(k, 0)
            reused.update((x.repository_id, x.lesson_id) for x in item.gateway.lesson_references)
    result["distinct_injected_lessons"] = len(reused)
    return result


def inventory(repository_id=None, offset=0, limit=25):
    from .memory import memory_db
    with memory_db() as db:
        table(db)
        sql = " FROM session_outcomes o"
        params = ()
        if repository_id:
            sql += " JOIN session_outcome_scopes s ON s.session_id=o.session_id WHERE s.repository_id=?"
            params = (repository_id,)
        total = db.execute("SELECT COUNT(*)" + sql, params).fetchone()[0]
        ordered = "SELECT o.record" + sql + " ORDER BY o.completed_at DESC,o.session_id DESC"
        rows = db.execute(ordered + " LIMIT ? OFFSET ?", (*params, limit, offset)).fetchall()
        recent = db.execute(ordered + " LIMIT 1000", params).fetchall()
    items = [Outcome.model_validate_json(row[0]) for row in rows]
    return {"total": total, "offset": offset, "page_summary": summarize(items),
            "recent_summary": summarize([Outcome.model_validate_json(row[0]) for row in recent]),
            "items": [x.model_dump(mode="json") for x in items]}


def from_lifecycle(report, repositories, *, final_snapshot=None):
    """Reduce only host-observed stages, never agent checkpoint claims."""
    stages = report["stages"]
    def result(name):
        return stages.get(name, {}).get("result") or {}
    validation = result("verification")
    checks = validation.get("reports", [])
    evidence = []
    status = "not_run"
    if stages.get("verification", {}).get("status") not in (None, "skipped"):
        if not checks:
            status = "unavailable"
        elif not validation.get("verified"):
            status = "failed"
        elif not final_snapshot:
            status = "unavailable"
        else:
            status = "passed"
            try:
                for check in checks:
                    if not check.get("snapshot") or not check.get("inputs_unchanged"):
                        status = "unavailable"
                        break
                    if check["snapshot"] != final_snapshot:
                        status = "changed"
                        break
                    evidence.append(VerificationEvidence(
                        repository_id=repositories[check["repository"]], snapshot=check["snapshot"],
                        spec_sha256=check["spec_sha256"], junit_sha256=check["junit"]["junit_sha256"],
                        tests=check["junit"]["tests"]))
                if status == "passed" and repositories[report["workspace"]] not in {str(e.repository_id) for e in evidence}:
                    status = "unavailable"
            except (KeyError, TypeError, ValueError):
                status = "unavailable"
    if report["state"] != "completed" and status == "passed":
        status = "unavailable"
    visual_gate = "not_run"
    if "visual_review" in stages:
        value = result("visual_review")
        visual_gate = value.get("status", "unavailable")
        if visual_gate == "audit_unavailable":
            visual_gate = "unavailable"
        if visual_gate == "model_reviewed" and value.get("verified") is not True:
            visual_gate = "unavailable"
    changes = result("detect_changes")
    refs = {(repositories[x["repository"]], x["id"]) for x in result("learning").get("stored", [])
            if x["repository"] in repositories}
    return Outcome(session_id=report["id"], primary=repositories[report["workspace"]],
                   repositories=tuple(repositories.values()), completed_at=report["completed_at"],
                   state=report["state"], exit_code=report["exit_code"],
                   changes_observed=stages.get("detect_changes", {}).get("status") == "ok",
                   changed_sources=sum(x["changed"] for x in changes.values()),
                   removed_sources=sum(x["removed"] for x in changes.values()),
                   verification=status, visual_gate=visual_gate, test_evidence=tuple(evidence) if status == "passed" else (),
                   candidates=tuple(LessonRef(repository_id=rid, lesson_id=i) for rid, i in sorted(refs)),
                   gateway=report.get("gateway_audit"), session_memory=report.get("session_memory"))
