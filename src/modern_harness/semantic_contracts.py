"""Bounded criterion-level model observations; neither test nor owner acceptance."""
from hashlib import sha256
import hmac
import json
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

MAX_SEMANTIC_CALLS = 24  # reserve two calls, including a possible independent critic
MAX_TEXT_BYTES = 24_000
MAX_REVIEW_BODY = 3 * 1024 * 1024
Id = Annotated[str, Field(pattern=r"^[A-Za-z][A-Za-z0-9_-]{0,31}$")]
Digest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
EvidenceId = Annotated[str, Field(pattern=r"^[TA][1-4]$")]
Short = Annotated[str, StringConstraints(strip_whitespace=True,min_length=1,max_length=180)]
Alias = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class SemanticSpec(Strict):
    """Owner-granted metadata only; no project file names or raw artifact bytes."""
    text_count: int = Field(ge=0,le=4)
    times_ms: tuple[int,...] = Field(default=(),max_length=3)
    vision_alias: Alias | None = None
    timeout_seconds: int = Field(ge=1,le=180)

    @model_validator(mode="after")
    def bounded(self):
        if bool(self.times_ms) != bool(self.vision_alias) or not (self.text_count or self.times_ms):
            raise ValueError("Semantic review needs text or explicitly configured vision evidence")
        if tuple(sorted(set(self.times_ms)))!=self.times_ms or any(t<0 or t>60000 for t in self.times_ms):
            raise ValueError("Invalid semantic capture timeline")
        return self


class Finding(Strict):
    criterion: Id
    verdict: Literal["supported","revise","unobservable"]
    observation: Short
    correction: Short | None = None
    evidence: tuple[EvidenceId,...] = Field(default=(),max_length=7)

    @model_validator(mode="after")
    def grounded(self):
        if len(set(self.evidence))!=len(self.evidence):
            raise ValueError("Duplicate semantic evidence reference")
        if self.verdict=="supported":
            if not self.evidence or self.correction is not None:
                raise ValueError("Support needs evidence and no open correction")
        elif self.correction is None or (self.verdict=="revise" and not self.evidence):
            raise ValueError("A discrepancy needs evidence; missing evidence needs a next action")
        return self


class Assessment(Strict):
    findings: tuple[Finding,...] = Field(min_length=1,max_length=10)

    @model_validator(mode="after")
    def distinct(self):
        if len({f.criterion for f in self.findings})!=len(self.findings):
            raise ValueError("Duplicate criterion")
        # Bound actual UTF-8 bytes, not just character count, for durable state.
        if len(self.model_dump_json().encode())>4800:
            raise ValueError("Semantic review exceeds durable budget")
        return self

    @property
    def verdict(self):
        if any(f.verdict=="revise" for f in self.findings):
            return "revise"
        if any(f.verdict=="unobservable" for f in self.findings):
            return "unobservable"
        return "supported"


class SemanticStart(Strict):
    run_id: UUID
    check_id: Id
    snapshot: Digest
    evidence_digest: Digest


class SemanticFinish(Strict):
    run_id: UUID
    check_id: Id
    assessment: Assessment | None = None
    # Only the local reviewer sets receipt status; missing/invalid inference is
    # incomplete, never an invented criterion decision.
    calls: int = Field(ge=0,le=2)
    reason: Literal["reviewed","model_incomplete","model_timeout","model_invalid","model_unavailable","evidence_unavailable","budget"]

    @model_validator(mode="after")
    def coherent(self):
        if (self.assessment is not None)!=(self.reason=="reviewed"):
            raise ValueError("Incomplete review cannot claim assessment")
        if self.assessment and (not self.calls or (self.assessment.verdict=="supported" and self.calls!=2)):
            raise ValueError("Optimistic review requires a second independent call")
        return self


class SemanticRecord(Strict):
    start: SemanticStart
    criteria: tuple[Id,...] = Field(min_length=1,max_length=10)
    finish: SemanticFinish | None = None

    @model_validator(mode="after")
    def coherent(self):
        if self.finish:
            if (self.finish.run_id,self.finish.check_id)!=(self.start.run_id,self.start.check_id):
                raise ValueError("Review identity mismatch")
            if self.finish.assessment and set(self.criteria)!={f.criterion for f in self.finish.assessment.findings}:
                raise ValueError("Review did not cover exactly the reserved criteria")
        return self

    @property
    def digest(self):
        return sha256(self.model_dump_json().encode()).hexdigest()

    @property
    def outcome(self):
        if not self.finish or not self.finish.assessment:
            return "incomplete","semantic_incomplete"
        verdict=self.finish.assessment.verdict
        return {"supported":("passed","completed"),"revise":("failed","semantic_revision"),
                "unobservable":("incomplete","semantic_unobservable")}[verdict]


def proof(key, grant, command):
    """Service-to-service MAC: scoped project credentials cannot forge reviewer transitions.

    No new credential: existing trusted Gateway/Knowledge service key. Canonical
    envelope binds exact project generation, writer, and optimistic revision.
    """
    raw=json.dumps({"domain":"goal-semantic-v1","project":str(grant.project_id),
        "generation":grant.generation,"session":str(grant.session_id),
        "change":command.model_dump(mode="json",exclude_none=True)},sort_keys=True,separators=(",",":")).encode()
    return hmac.new(key.encode(),raw,sha256).hexdigest()
