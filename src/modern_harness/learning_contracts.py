"""Shared candidate and evidence contracts, independent of persistence."""
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .contracts import PUBLIC_RESEARCH_ID


class Evidence(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source: str = Field(min_length=1, max_length=2048)
    line: int = Field(ge=1)
    offset: int = Field(default=0, ge=0)
    digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    relation: Literal["supports", "contradicts", "qualifies"] | None = None

    def identity(self):
        return self.source, self.line, self.offset, self.digest


class ConflictResolution(BaseModel):
    model_config = ConfigDict(extra="forbid")
    previous_id: int = Field(ge=1)
    rationale: str = Field(min_length=10, max_length=2000)


class ResolveConflict(BaseModel):
    model_config = ConfigDict(extra="forbid")
    claim: str = Field(min_length=1, max_length=4000)
    rationale: str = Field(min_length=10, max_length=2000)
    evidence: list[Evidence] = Field(min_length=1, max_length=8)


class Candidate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    repository_id: str = Field(pattern=r"^[a-f0-9-]{36}$")
    kind: Literal["fact", "rule", "decision", "failure", "procedure"]
    claim: str = Field(min_length=1, max_length=4000)
    model: str = Field(min_length=1, max_length=200)
    evidence: list[Evidence] = Field(min_length=1, max_length=8)
    resolution: ConflictResolution | None = None

    @model_validator(mode="after")
    def comparison_evidence(self):
        relations = [e.relation for e in self.evidence]
        if self.resolution and (not self.resolution.rationale.strip() or not any(relations)):
            raise ValueError("Invalid reviewed resolution")
        if "qualifies" in relations and self.resolution is None:
            raise ValueError("Only a reviewed conflict resolution may qualify evidence")
        if any(relations):
            from .research import public_url
            if (self.repository_id != PUBLIC_RESEARCH_ID or None in relations
                    or "supports" not in relations or self.kind != "fact"
                    or len({e.identity() for e in self.evidence}) != len(relations)):
                raise ValueError("Comparative public findings require distinct, classified public evidence")
            for evidence in self.evidence:
                public_url(evidence.source)
                if urlsplit(evidence.source).query:
                    raise ValueError("Public evidence URL must not carry a query")
        return self

    def assessment(self):
        if not any(e.relation for e in self.evidence):
            return None
        if any(e.relation == "contradicts" for e in self.evidence):
            return "conflicted"
        # Separate hosts and content digests are NOT proof of independent publishers.
        from .research import public_url
        origins = {public_url(e.source)[0] for e in self.evidence if e.relation == "supports"}
        digests = {e.digest for e in self.evidence if e.relation == "supports"}
        return "multiple_origins" if len(origins) >= 2 and len(digests) >= 2 else "single_source"


class Review(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: Literal["approved", "rejected"]


