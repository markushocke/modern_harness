"""Server-owned generation namespaces. No client-supplied storage paths.

A project token authorizes exactly one generation. Legacy requests never enter
these namespaces, including when a legacy caller guesses repository IDs.
"""
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
import os
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator
from .check_contracts import CheckDescriptor, MAX_CHECKS, ADAPTIVE_VISUAL_ID
from .semantic_contracts import Alias


class ProjectGeneration(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    project_id: UUID
    generation: int = Field(ge=1, le=2**31 - 1)

    @property
    def namespace(self):
        return f"p_{self.project_id.hex}_g{self.generation}"


class ProjectGrant(ProjectGeneration):
    session_id: UUID
    repositories: tuple[UUID, ...] = Field(min_length=1, max_length=8)
    public_research: bool = False
    learning: bool = True
    notes: bool = True
    live_research: bool = True
    deep_research: bool = True
    visual_research: bool = True
    artifact_review: bool = True
    goal_workflow: bool = False
    goal_checks: tuple[CheckDescriptor,...] = Field(default=(),max_length=MAX_CHECKS)
    adaptive_vision_alias: Alias | None = None
    read_only: bool = False

    @model_validator(mode="after")
    def check_scope(self):
        if self.goal_checks and (not self.goal_workflow or self.read_only
                or len({c.id for c in self.goal_checks})!=len(self.goal_checks)
                or sum(c.kind=="semantic" for c in self.goal_checks)>1):
            raise ValueError("Iteration checks require a scoped goal writer with distinct recipes")
        if any(c.id == ADAPTIVE_VISUAL_ID for c in self.goal_checks):
            raise ValueError("Adaptive visual identity is reserved")
        if self.adaptive_vision_alias and (not self.goal_workflow or self.read_only
                or len(self.goal_checks) >= MAX_CHECKS or any(c.kind == "semantic" for c in self.goal_checks)):
            raise ValueError("Adaptive visual requires a goal writer and a free semantic slot")
        return self

    def allows(self, rid):
        from .contracts import PUBLIC_RESEARCH_ID
        return str(rid) in {str(x) for x in self.repositories} or (
            self.public_research and str(rid) == PUBLIC_RESEARCH_ID)


@dataclass(frozen=True)
class StorageScope:
    generation: ProjectGeneration
    grant: ProjectGrant | None = None

    @property
    def namespace(self):
        return self.generation.namespace


storage_scope: ContextVar[StorageScope | None] = ContextVar("project_storage_scope", default=None)


def legacy_memory_path():
    return Path(os.getenv("MEMORY_DB", "/data/memory.db"))


def project_storage_root():
    return legacy_memory_path().parent / "projects-v1"


def memory_path():
    scope = storage_scope.get()
    if scope is None:
        return legacy_memory_path()
    folder = project_storage_root() / scope.namespace
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    return folder / "memory.db"


def collection_name(fingerprint):
    scope = storage_scope.get()
    return "knowledge_v2_" + fingerprint + ("_" + scope.namespace if scope else "")
