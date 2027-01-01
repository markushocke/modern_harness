"""Bounded, versioned project objectives and advisory execution state.

Model/agent proposals and host observations are deliberately different from
owner acceptance. No model-generated command, path or test result is executed
or treated as trusted verification. Storage lives in the generation namespace.
"""
from contextlib import closing
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
import sqlite3
from typing import Annotated, Literal
from uuid import UUID, uuid4

from .check_contracts import (CheckRun, CheckResult, CheckDescriptor, MAX_CHECKS, MAX_CHECK_RUNS, MAX_RETAINED_RUNS,
                              ADAPTIVE_VISUAL_ID, valid_adaptive_descriptor)
from .semantic_contracts import SemanticStart, SemanticFinish, SemanticRecord, MAX_SEMANTIC_CALLS

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

MAX_OBJECTIVE = 4000
MAX_MODEL_CALLS = 4
MAX_ATTEMPTS = 3
MAX_HISTORY = 64
MAX_STATE_BYTES = 65536
Short = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=240)]
Id = Annotated[str, StringConstraints(pattern=r"^[A-Za-z][A-Za-z0-9_-]{0,15}$")]
Digest = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]
Objective = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_OBJECTIVE)]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Criterion(Strict):
    id: Id
    requirement: Short
    acceptance: Short
    method: Literal["functional", "visual", "performance", "inspection", "manual"]
    required: bool = True


class Milestone(Strict):
    id: Id
    deliverable: Short
    criteria: tuple[Id, ...] = Field(min_length=1, max_length=12)
    depends_on: tuple[Id, ...] = Field(default=(), max_length=8)
    check: Short


class Gap(Strict):
    criterion: Id
    question: Short
    public_research: bool = False


class GoalProposal(Strict):
    applicable: bool
    vision: Annotated[str, StringConstraints(strip_whitespace=True, max_length=1600)] = ""
    criteria: tuple[Criterion, ...] = Field(default=(), max_length=10)
    milestones: tuple[Milestone, ...] = Field(default=(), max_length=8)
    assumptions: tuple[Short, ...] = Field(default=(), max_length=5)
    gaps: tuple[Gap, ...] = Field(default=(), max_length=4)

    @model_validator(mode="after")
    def linked(self):
        if not self.applicable:
            if self.vision or self.criteria or self.milestones or self.assumptions or self.gaps:
                raise ValueError("An inapplicable task must have an empty proposal")
            return self
        if not self.vision or not self.criteria or not self.milestones:
            raise ValueError("Applicable objective requires vision, criteria and milestones")
        ids = {c.id for c in self.criteria}
        if len(ids) != len(self.criteria) or not any(c.required for c in self.criteria):
            raise ValueError("Distinct criteria and at least one required criterion")
        seen, covered = set(), set()
        for step in self.milestones:
            # Topological order is part of the contract; no cyclic, forward or
            # missing dependencies, no duplicate criterion references.
            if (step.id in seen or not set(step.depends_on) <= seen or
                    not set(step.criteria) <= ids or len(set(step.criteria)) != len(step.criteria) or
                    len(set(step.depends_on)) != len(step.depends_on)):
                raise ValueError("Invalid ordered milestone dependencies or criterion references")
            seen.add(step.id)
            covered.update(step.criteria)
        if covered != ids or any(g.criterion not in ids for g in self.gaps):
            raise ValueError("Every criterion must have a milestone; gaps must be criterion-linked")
        return self


class GoalCritique(Strict):
    accepted: bool
    issues: tuple[Short, ...] = Field(default=(), max_length=6)

    @model_validator(mode="after")
    def reason(self):
        if not self.accepted and not self.issues:
            raise ValueError("Rejected proposal needs concrete issues")
        if self.accepted and self.issues:
            raise ValueError("Open issues prevent model acceptance")
        return self


class Attempt(Strict):
    milestone: Id
    outcome: Literal["reported", "needs_revision", "blocked"]
    observation: Short
    next_action: Short
    check_run: UUID | None = None


class CheckFinish(Strict):
    run_id: UUID
    results: tuple[CheckResult, ...] = Field(min_length=1,max_length=MAX_CHECKS)


class ResearchEvidence(Strict):
    digest: Digest
    kind: Literal["live_public_reference", "live_public_assessment", "live_public_research_synthesis", "public_reference"]
    assessment: Annotated[str, StringConstraints(min_length=1, max_length=80)]
    excerpt: Annotated[str, StringConstraints(min_length=1, max_length=600)]


class HostEvidence(Strict):
    kind: Literal["functional", "browser", "visual"]
    # Receipt identifies a bounded host-generated observation, not an arbitrary
    # agent path/command or assertion of all requirements being met.
    receipt: Digest
    outcome: Literal["passed", "failed", "incomplete"]
    snapshot: Digest | None = None
    observation: Short


class OwnerReview(Strict):
    criterion: Id
    outcome: Literal["accepted", "rejected", "unverified"]
    observation: Short


class GoalState(Strict):
    id: UUID
    revision: int = Field(ge=1)
    objective: Objective
    origin: Literal["owner", "automatic_prompt"]
    updated_at: datetime
    model_calls: int = Field(default=0, ge=0, le=MAX_MODEL_CALLS)
    proposal: GoalProposal | None = None
    critique: GoalCritique | None = None
    research: Literal["not_requested", "reserved", "retrieved", "incomplete"] = "not_requested"
    research_digests: tuple[Digest, ...] = Field(default=(), max_length=12)
    research_notes: tuple[ResearchEvidence, ...] = Field(default=(), max_length=6)
    attempts: tuple[Attempt, ...] = Field(default=(), max_length=24)
    evidence: tuple[HostEvidence, ...] = Field(default=(), max_length=24)
    reviews: tuple[OwnerReview, ...] = Field(default=(), max_length=10)
    check_count: int = Field(default=0,ge=0,le=MAX_CHECK_RUNS)
    semantic_calls_reserved: int = Field(default=0,ge=0,le=MAX_SEMANTIC_CALLS)
    check_runs: tuple[CheckRun,...] = Field(default=(),max_length=MAX_RETAINED_RUNS)

    def relevant_checks(self, descriptors, milestone):
        if not self.proposal:
            return ()
        step=next((m for m in self.proposal.milestones if m.id==milestone),None)
        if step is None:
            return ()
        methods={c.method for c in self.proposal.criteria if c.id in step.criteria}
        # Final milestone always reruns the complete owner-enrolled suite.
        # This catches cross-milestone regressions and supports final-only
        # integration checks without blocking foundational implementation.
        if self.proposal.milestones[-1].id==milestone:
            return tuple(descriptors)
        return tuple(d for d in descriptors if d.phase=="milestone" and methods.intersection(d.methods))

    def needs_adaptive_visual(self, milestone):
        if not self.proposal:
            return False
        step=next((m for m in self.proposal.milestones if m.id==milestone),None)
        return bool(step and any(c.required and c.method=="visual" and
            (c.id in step.criteria or step==self.proposal.milestones[-1]) for c in self.proposal.criteria))

    def resolve_checks(self, descriptors, milestone, alias=None, adaptive=None):
        enrolled=self.relevant_checks(descriptors,milestone)
        if alias and self.needs_adaptive_visual(milestone):
            if not valid_adaptive_descriptor(adaptive,alias):
                raise GoalConflict("A bounded adaptive visual capture plan is required")
            return (*enrolled,adaptive)
        if adaptive is not None:
            raise GoalConflict("Adaptive visual capture is not authorized for this milestone")
        return enrolled

    def validates_run(self, descriptors, run, alias=None):
        adaptive=next((d for d in run.checks if d.id==ADAPTIVE_VISUAL_ID),None)
        try:
            return self.resolve_checks(descriptors,run.milestone,alias,adaptive)==run.checks
        except GoalConflict:
            return False

    def semantic_criteria(self, descriptor, milestone):
        if not self.proposal:
            return ()
        step=next((m for m in self.proposal.milestones if m.id==milestone),None)
        if step is None:
            return ()
        # Cross-milestone semantic regression at the final step; never use
        # the evaluator to certify unselected/manual/performance criteria.
        final=step.id==self.proposal.milestones[-1].id
        return tuple(c for c in self.proposal.criteria if c.required and c.method in descriptor.methods
                     and (final or c.id in step.criteria))

    @property
    def objective_digest(self):
        return sha256(self.objective.encode()).hexdigest()

    def next_milestone(self):
        if not self.proposal or not self.proposal.applicable:
            return None
        reported = set()
        previous = -1
        for step in self.proposal.milestones:
            rows = [(i, a) for i,a in enumerate(self.attempts) if a.milestone == step.id]
            if rows and rows[-1][1].outcome == "reported" and rows[-1][0] > previous and set(step.depends_on) <= reported:
                reported.add(step.id)
                previous = rows[-1][0]
            else:
                # Ordered milestones: re-open the earliest incomplete step,
                # never treat exhaustion as success.
                return step.id
        return None

    def status(self):
        if not self.proposal:
            return "qualification_pending" if self.model_calls < MAX_MODEL_CALLS else "qualification_incomplete"
        if not self.proposal.applicable:
            return "not_applicable"
        if not self.critique or not self.critique.accepted:
            return "proposal_unqualified" if self.model_calls < MAX_MODEL_CALLS else "qualification_incomplete"
        if any(r.outcome == "rejected" for r in self.reviews):
            return "correction_required"
        step = self.next_milestone()
        if step:
            rows = [a for a in self.attempts if a.milestone == step]
            return "iteration_exhausted" if len(rows) >= MAX_ATTEMPTS else (
                "blocked" if rows and rows[-1].outcome == "blocked" else "in_progress")
        required = {c.id for c in self.proposal.criteria if c.required}
        return "owner_accepted" if required <= {r.criterion for r in self.reviews if r.outcome == "accepted"} else "awaiting_validation"

    def view(self):
        return {**self.model_dump(mode="json"), "status": self.status(),
                "next_milestone": self.next_milestone(), "objective_digest": self.objective_digest,
                "remaining_model_calls": MAX_MODEL_CALLS-self.model_calls,
                "remaining_check_runs":MAX_CHECK_RUNS-self.check_count,
                "remaining_semantic_calls":MAX_SEMANTIC_CALLS-self.semantic_calls_reserved,
                "note": "Model review and reported progress are advisory; owner acceptance applies to recorded observations only."}

    def context(self):
        """A compact, prioritized task packet, not an ever-growing transcript."""
        proposal = self.proposal
        step = self.next_milestone()
        rows = [a.model_dump(mode="json") for a in self.attempts if a.milestone == step][-1:]
        # Do not let a model-generated artifact claim authority over the user.
        return {"goal_id": str(self.id), "revision": self.revision, "status": self.status(),
                "objective": self.objective, "vision": proposal.vision if proposal else None,
                "criteria": [c.model_dump(mode="json") for c in proposal.criteria] if proposal else [],
                "next_milestone": next((m.model_dump(mode="json") for m in proposal.milestones if m.id == step), None) if proposal else None,
                "assumptions": list(proposal.assumptions) if proposal else [],
                "gaps": [g.model_dump(mode="json") for g in proposal.gaps] if proposal else [],
                "critique_issues": list(self.critique.issues) if self.critique else [],
                "last_attempt": rows, "research": self.research,
                "research_notes_untrusted": [r.model_dump(mode="json") for r in self.research_notes[:2]],
                "owner_reviews": [r.model_dump(mode="json") for r in self.reviews],
                "sandbox_checks_advisory": [r.model_dump(mode="json",exclude_none=True) for r in self.check_runs if r.milestone==step][-1:],
                "observations": [{"kind": e.kind, "outcome": e.outcome, "observation": e.observation} for e in self.evidence[-3:]]}


class Change(Strict):
    revision: int = Field(ge=0)
    action: Literal["begin", "reserve_model", "proposal", "critique", "research_reserve", "research_result", "progress", "evidence", "owner_review", "owner_set", "check_start", "check_finish", "semantic_start", "semantic_finish"]
    objective: Objective | None = None
    proposal: GoalProposal | None = None
    critique: GoalCritique | None = None
    attempt: Attempt | None = None
    evidence: HostEvidence | None = None
    review: OwnerReview | None = None
    research_notes: tuple[ResearchEvidence, ...] | None = Field(default=None, max_length=6)
    check_milestone: Id | None = None
    adaptive_check: CheckDescriptor | None = None
    check_finish: CheckFinish | None = None
    semantic_start: SemanticStart | None = None
    semantic_finish: SemanticFinish | None = None

    @model_validator(mode="after")
    def payload(self):
        field = {"begin":"objective", "owner_set":"objective", "proposal":"proposal", "critique":"critique",
                 "progress":"attempt", "evidence":"evidence", "owner_review":"review", "research_result":"research_notes",
                 "check_start":"check_milestone","check_finish":"check_finish",
                 "semantic_start":"semantic_start","semantic_finish":"semantic_finish"}.get(self.action)
        supplied = {n for n in ("objective", "proposal", "critique", "attempt", "evidence", "review", "research_notes", "check_milestone", "check_finish", "semantic_start", "semantic_finish") if getattr(self,n) is not None}
        if self.adaptive_check is not None and self.action!="check_start":
            raise ValueError("Adaptive descriptor is permitted only at check reservation")
        if supplied != ({field} if field else set()):
            raise ValueError("Mutation must have exactly the declared payload")
        return self


class GoalConflict(ValueError):
    pass


def changed(state, command, *, owner=False, descriptors=(), session=None, reviewer=False, adaptive_vision_alias=None):
    """Pure state transition; storage supplies revision and atomicity."""
    if command.revision != (state.revision if state else 0):
        raise GoalConflict("Objective changed; reload current revision")
    action = command.action
    if (action in ("owner_set", "owner_review", "evidence")) != owner:
        raise PermissionError("Owner-only objective operation")
    if action in ("semantic_start","semantic_finish") and not reviewer:
        raise PermissionError("Trusted semantic reviewer required")
    revision = command.revision + 1
    stamp = datetime.now(timezone.utc)
    if action in ("begin", "owner_set"):
        if action == "begin" and state and (state.status() != "not_applicable" or state.origin == "owner" or state.objective == command.objective):
            raise GoalConflict("An objective is already active")
        return GoalState(id=uuid4(), revision=revision, objective=command.objective,
                         origin="owner" if owner else "automatic_prompt", updated_at=stamp)
    if state is None:
        raise GoalConflict("No active objective")
    patch = {"revision": revision, "updated_at": stamp}
    if action == "reserve_model":
        if state.model_calls >= MAX_MODEL_CALLS or state.status() == "not_applicable" or (state.critique and state.critique.accepted):
            raise GoalConflict("Qualification budget exhausted or qualification complete")
        patch["model_calls"] = state.model_calls + 1
    elif action == "proposal":
        if not state.model_calls or state.attempts or (state.critique and state.critique.accepted):
            raise GoalConflict("Cannot replace qualified/in-progress proposal")
        if state.origin == "owner" and not command.proposal.applicable:
            raise GoalConflict("Owner-defined goal cannot be dismissed automatically")
        patch.update(proposal=command.proposal, critique=None, reviews=())
    elif action == "critique":
        if not state.proposal or not state.proposal.applicable or state.model_calls < 2 or (state.critique and state.critique.accepted):
            raise GoalConflict("Critique requires an applicable draft and a reserved review call")
        patch["critique"] = command.critique
    elif action == "research_reserve":
        if not state.proposal or not any(g.public_research for g in state.proposal.gaps) or state.research != "not_requested":
            raise GoalConflict("No new automatic public gap research available")
        patch["research"] = "reserved"
    elif action == "research_result":
        if state.research != "reserved":
            raise GoalConflict("Research was not reserved")
        patch.update(research="retrieved" if command.research_notes else "incomplete",
                     research_digests=tuple(dict.fromkeys(r.digest for r in command.research_notes)),
                     research_notes=command.research_notes)
    elif action == "check_start":
        step=command.check_milestone
        if session is None or state.status() not in ("in_progress","blocked","correction_required") or state.next_milestone()!=step:
            raise GoalConflict("Check requires the current actionable milestone")
        relevant=state.resolve_checks(descriptors,step,adaptive_vision_alias,command.adaptive_check)
        if (not relevant or state.check_count>=MAX_CHECK_RUNS
                or sum(a.milestone==step for a in state.attempts)>=MAX_ATTEMPTS):
            raise GoalConflict("No enrolled checks or objective/milestone check budget exhausted")
        prior=list(state.check_runs)
        if prior and prior[-1].status=="running":
            old=prior[-1]
            if old.session==session and (stamp-old.started_at).total_seconds()<300:
                raise GoalConflict("A check run is already active")
            prior[-1]=old.model_copy(update={"status":"interrupted"})
        run=CheckRun(id=uuid4(),session=session,milestone=step,started_at=stamp,checks=relevant)
        # Detailed semantic feedback is retained in the last two runs, with
        # older revisions preserved in the existing bounded journal.
        recent=tuple((*prior,run)[-MAX_RETAINED_RUNS:])
        recent=tuple(r.model_copy(update={"semantic":None}) if i<len(recent)-2 else r for i,r in enumerate(recent))
        patch.update(check_count=state.check_count+1,check_runs=recent,reviews=())
    elif action in ("semantic_start","semantic_finish"):
        item=command.semantic_start if action=="semantic_start" else command.semantic_finish
        run=state.check_runs[-1] if state.check_runs else None
        descriptor=next((d for d in run.checks if d.kind=="semantic" and d.id==item.check_id),None) if run else None
        if (not run or run.status!="running" or run.id!=item.run_id or run.session!=session or not descriptor
                or not state.validates_run(descriptors,run,adaptive_vision_alias) or (stamp-run.started_at).total_seconds()>300):
            raise GoalConflict("Semantic review outside active reservation")
        if action=="semantic_start":
            criteria=state.semantic_criteria(descriptor,run.milestone)
            if run.semantic or not criteria or state.semantic_calls_reserved+2>MAX_SEMANTIC_CALLS:
                raise GoalConflict("Semantic review already reserved, lacks criteria or exhausted budget")
            criterion_ids=tuple(c.id for c in criteria)
            if any(previous.milestone==run.milestone and (descriptor in previous.checks or
                    descriptor.id==ADAPTIVE_VISUAL_ID and any(d.id==ADAPTIVE_VISUAL_ID for d in previous.checks)) and previous.semantic and
                    previous.semantic.finish and previous.semantic.finish.assessment and
                    previous.semantic.finish.assessment.verdict!="supported" and
                    previous.semantic.criteria==criterion_ids and previous.semantic.start.snapshot==item.snapshot and
                    previous.semantic.start.evidence_digest==item.evidence_digest for previous in state.check_runs[:-1]):
                raise GoalConflict("Change the artifact or evidence before repeating a negative semantic review")
            record=SemanticRecord(start=item,criteria=criterion_ids)
            patch["semantic_calls_reserved"]=state.semantic_calls_reserved+2
        else:
            if not run.semantic or run.semantic.finish:
                raise GoalConflict("No pending semantic review")
            record=SemanticRecord(start=run.semantic.start,criteria=run.semantic.criteria,finish=item)
            if item.assessment:
                allowed={f"T{i}" for i in range(1,descriptor.semantic.text_count+1)}|{f"A{i}" for i in range(1,len(descriptor.semantic.times_ms)+1)}
                methods={c.id:c.method for c in state.semantic_criteria(descriptor,run.milestone)}
                for f in item.assessment.findings:
                    if (not set(f.evidence)<=allowed or (f.verdict=="supported" and methods[f.criterion]=="visual"
                            and not any(e.startswith("A") for e in f.evidence))):
                        raise GoalConflict("Semantic finding refers to missing or unsuitable evidence")
        patch.update(check_runs=(*state.check_runs[:-1],run.model_copy(update={"semantic":record})),reviews=())
    elif action == "check_finish":
        if not state.check_runs:
            raise GoalConflict("No active check reservation")
        run=state.check_runs[-1]
        finish=command.check_finish
        if (run.status!="running" or run.id!=finish.run_id or run.session!=session
                or not state.validates_run(descriptors,run,adaptive_vision_alias)
                or (stamp-run.started_at).total_seconds()>300):
            raise GoalConflict("Check reservation is stale or outside scope")
        for result in finish.results:
            if result.kind!="semantic":
                continue
            # A positive/negative model decision must match the service-authenticated
            # receipt. Local collection failures may only remain incomplete.
            if result.outcome!="incomplete" or result.reason in ("semantic_unobservable","semantic_incomplete"):
                record=run.semantic
                if (not record or not record.finish or result.id!=record.start.check_id or
                        result.snapshot!=record.start.snapshot or result.execution_digest!=record.digest or
                        (result.outcome,result.reason)!=record.outcome):
                    raise GoalConflict("Semantic result requires the matching reviewer receipt")
        completed=CheckRun.model_validate({**run.model_dump(),"status":"completed","results":finish.results,
                                           "finished_revision":revision})
        patch.update(check_runs=(*state.check_runs[:-1],completed),reviews=())
    elif action == "progress":
        a = command.attempt
        if not state.proposal or not state.proposal.applicable or not state.critique or not state.critique.accepted or state.status() == "owner_accepted":
            raise GoalConflict("No actionable objective")
        ids = [m.id for m in state.proposal.milestones]
        if a.milestone not in ids:
            raise GoalConflict("Unknown milestone")
        step = state.next_milestone()
        # Allow reopening a previous step, but not skipping an unfinished one.
        if step and ids.index(a.milestone) > ids.index(step):
            raise GoalConflict("Finish or resolve the preceding milestone first")
        if step != a.milestone and a.outcome == "reported":
            raise GoalConflict("Cannot report a later or already reported step")
        if sum(x.milestone == a.milestone for x in state.attempts) >= MAX_ATTEMPTS:
            raise GoalConflict("Milestone iteration budget exhausted")
        relevant=state.relevant_checks(descriptors,a.milestone)
        run=state.check_runs[-1] if state.check_runs else None
        if run and run.status=="running" and run.session==session and (stamp-run.started_at).total_seconds()<300:
            raise GoalConflict("Wait for the active check run")
        requires_check=bool(relevant or (adaptive_vision_alias and state.needs_adaptive_visual(a.milestone)))
        if a.check_run is not None or (requires_check and a.outcome=="reported"):
            if (not run or run.id!=a.check_run or run.milestone!=a.milestone or run.session!=session
                    or run.status!="completed" or run.finished_revision!=state.revision or not state.validates_run(descriptors,run,adaptive_vision_alias)):
                raise GoalConflict("Progress requires a fresh observation of enrolled checks")
            if a.outcome=="reported" and not run.passed:
                raise GoalConflict("Enrolled checks requested correction or are incomplete")
        # Reopening invalidates downstream reports, not the historical log
        # (revision history preserves them). Retain previous attempts so their
        # budgets cannot be reset. next_milestone remains blocked on this step.
        patch.update(attempts=(*state.attempts, a), reviews=())
    elif action == "evidence":
        if command.evidence in state.evidence:
            return state
        patch.update(evidence=(*state.evidence[-23:], command.evidence), reviews=())
    elif action == "owner_review":
        if not state.proposal or command.review.criterion not in {c.id for c in state.proposal.criteria}:
            raise GoalConflict("Review requires a known criterion")
        if command.review.outcome == "accepted" and state.next_milestone() is not None:
            raise GoalConflict("Report all milestones before accepting final criteria")
        patch["reviews"] = (*[r for r in state.reviews if r.criterion != command.review.criterion], command.review)
    return GoalState.model_validate({**state.model_dump(), **patch})


class GoalStore:
    def __init__(self, path):
        self.path = Path(path)

    def _open(self):
        self.path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=10)
        db.execute("CREATE TABLE IF NOT EXISTS objective (revision INTEGER PRIMARY KEY, document TEXT NOT NULL)")
        return db

    @staticmethod
    def _latest(db):
        row = db.execute("SELECT document FROM objective ORDER BY revision DESC LIMIT 1").fetchone()
        return GoalState.model_validate_json(row[0]) if row else None

    def read(self):
        if not self.path.exists():
            return None
        with closing(self._open()) as db:
            return self._latest(db)

    def history(self, limit=MAX_HISTORY):
        if not self.path.exists():
            return []
        with closing(self._open()) as db:
            return [GoalState.model_validate_json(row[0]) for row in db.execute(
                "SELECT document FROM objective ORDER BY revision DESC LIMIT ?", (min(MAX_HISTORY,limit),))]

    def apply(self, command, *, owner=False, descriptors=(), session=None, reviewer=False, adaptive_vision_alias=None):
        command = Change.model_validate(command)
        with closing(self._open()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            previous = self._latest(db)
            state = changed(previous, command, owner=owner, descriptors=descriptors, session=session, reviewer=reviewer, adaptive_vision_alias=adaptive_vision_alias)
            if state == previous:
                return state
            raw = state.model_dump_json()
            if len(raw.encode()) > MAX_STATE_BYTES:
                raise GoalConflict("Objective state budget exhausted")
            db.execute("INSERT INTO objective VALUES (?,?)", (state.revision,raw))
            db.execute("DELETE FROM objective WHERE revision <= ?", (state.revision-MAX_HISTORY,))
            return state
