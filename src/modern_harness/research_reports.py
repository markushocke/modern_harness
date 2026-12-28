"""Bounded advisory research reports carried by the existing outcome audit.

No raw task, search query, source text, model output transcript, media bytes or
credentials. Public model-generated domain labels and criteria are retained
only with the separate operator report opt-in.
"""
from typing import Literal
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .learning_contracts import Evidence
from .research import public_url


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ResearchFindingRef(Strict):
    id: str = Field(pattern=r"^[a-f0-9]{64}$")
    assessment: Literal["single_source", "multiple_origins", "conflicted"]
    evidence: tuple[Evidence, ...] = Field(min_length=1, max_length=6)

    @model_validator(mode="after")
    def public_only(self):
        for evidence in self.evidence:
            public_url(evidence.source)
            if urlsplit(evidence.source).query:
                raise ValueError("Invalid public evidence URL")
        if len({e.identity() for e in self.evidence}) != len(self.evidence):
            raise ValueError("Duplicate evidence identity")
        return self


class ResearchTopicReport(Strict):
    question: str = Field(min_length=1, max_length=240)
    status: Literal["unresearched", "incomplete", "reviewed"]
    visual_status: Literal["not_requested", "incomplete", "compared"] = "not_requested"
    indexed_fragments: int = Field(ge=0, le=5)
    web_rounds: int = Field(ge=0, le=3)
    gaps: tuple[str, ...] = Field(default=(), max_length=4)
    findings: tuple[ResearchFindingRef, ...] = Field(default=(), max_length=4)

    @model_validator(mode="after")
    def coherent(self):
        if any(not gap or len(gap) > 240 for gap in self.gaps):
            raise ValueError("Invalid research gap")
        if self.status == "reviewed" and (self.gaps or not self.findings
                or any(f.assessment != "multiple_origins" for f in self.findings)):
            raise ValueError("Reviewed topic lacks corroboration")
        return self


class ResearchCriterion(Strict):
    text: str = Field(min_length=1, max_length=400)
    findings: tuple[str, ...] = Field(min_length=1, max_length=8)


class DeepResearchReport(Strict):
    id: UUID
    model: str = Field(min_length=1, max_length=200)
    status: Literal["not_needed", "incomplete", "reviewed"]
    elapsed_ms: int = Field(ge=0, le=3600000)
    model_calls: int = Field(ge=0, le=50)
    reasoning_reported: int = Field(ge=0, le=50)
    indexed_queries: int = Field(ge=0, le=8)
    web_searches: int = Field(ge=0, le=12)
    reason: str | None = Field(default=None, max_length=120)
    topics: tuple[ResearchTopicReport, ...] = Field(default=(), max_length=8)
    criteria: tuple[ResearchCriterion, ...] = Field(default=(), max_length=8)
    unresolved: tuple[str, ...] = Field(default=(), max_length=10)

    @model_validator(mode="after")
    def coherent(self):
        if self.reasoning_reported > self.model_calls:
            raise ValueError("Invalid reasoning observation count")
        ids = {f.id for topic in self.topics for f in topic.findings}
        if any(len(set(c.findings)) != len(c.findings) or any(x not in ids for x in c.findings)
               for c in self.criteria):
            raise ValueError("Criterion lacks a referenced finding")
        if any(not gap or len(gap) > 240 for gap in self.unresolved):
            raise ValueError("Invalid unresolved research gap")
        if self.status == "reviewed" and (not self.topics or not self.criteria or self.unresolved
                or any(t.status != "reviewed" or t.visual_status == "incomplete" for t in self.topics)):
            raise ValueError("Reviewed report lacks coverage")
        if self.status == "not_needed" and (self.topics or self.criteria or self.unresolved):
            raise ValueError("No-research report contains research")
        return self
