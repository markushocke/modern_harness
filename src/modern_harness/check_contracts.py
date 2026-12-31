"""Small generation-scoped contracts for advisory in-session measurements.

The sandbox can report these values. They are never owner verification or
signed receipts, even when the managed MCP actually ran a check.
"""
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

CheckId = Annotated[str, Field(pattern=r"^[a-zA-Z][a-zA-Z0-9_-]{0,31}$")]
Digest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
Method = Literal["functional", "visual", "performance", "inspection", "manual"]
MAX_CHECKS = 3
MAX_CHECK_RUNS = 24
MAX_RETAINED_RUNS = 8


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class CheckDescriptor(Strict):
    id: CheckId
    kind: Literal["command", "browser"]
    methods: tuple[Method, ...] = Field(min_length=1, max_length=5)
    phase: Literal["milestone","final"] = "milestone"
    digest: Digest

    @model_validator(mode="after")
    def unique_methods(self):
        if len(set(self.methods)) != len(self.methods):
            raise ValueError("Duplicate check method")
        return self


class CheckResult(Strict):
    id: CheckId
    digest: Digest
    kind: Literal["command", "browser"]
    outcome: Literal["passed", "failed", "incomplete"]
    reason: Literal["completed", "exit_nonzero", "junit_failed", "junit_missing",
                    "input_unavailable", "input_changed", "execution_unavailable",
                    "timeout", "budget", "capture_failed", "browser_missing", "browser_launch_failed",
                    "browser_navigation_failed", "browser_page_failed", "browser_snapshot_failed",
                    "webgl_missing",
                    "loop_difference", "motion_missing", "invalid_capture"]
    duration_ms: int = Field(ge=0, le=3_600_000)
    snapshot: Digest | None = None
    execution_digest: Digest | None = None
    tests: int | None = Field(default=None, ge=0, le=1_000_000)
    failures: int | None = Field(default=None, ge=0, le=1_000_000)
    errors: int | None = Field(default=None, ge=0, le=1_000_000)
    skipped: int | None = Field(default=None, ge=0, le=1_000_000)
    exit_code: int | None = Field(default=None, ge=-255, le=255)
    webgl: bool | None = None
    loop_mae: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)
    motion_fraction: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)

    @model_validator(mode="after")
    def coherent(self):
        if (self.outcome == "passed") != (self.reason == "completed"):
            raise ValueError("Check outcome/reason mismatch")
        if self.outcome == "passed" and (not self.snapshot or not self.execution_digest or self.exit_code != 0):
            raise ValueError("Passing observation requires unchanged inputs and a completed invocation")
        if self.kind == "command" and any(v is not None for v in (self.webgl,self.loop_mae,self.motion_fraction)):
            raise ValueError("Browser measurements cannot describe an argv check")
        if self.kind == "browser" and any(v is not None for v in (self.tests,self.failures,self.errors,self.skipped)):
            raise ValueError("JUnit counts cannot describe a browser check")
        if self.outcome == "passed" and self.tests is not None and (
                self.tests == 0 or any(v != 0 for v in (self.failures,self.errors,self.skipped))):
            raise ValueError("Passing JUnit observation requires executed successful tests")
        return self


class CheckRun(Strict):
    id: UUID
    session: UUID
    milestone: CheckId
    started_at: datetime
    checks: tuple[CheckDescriptor, ...] = Field(min_length=1,max_length=MAX_CHECKS)
    status: Literal["running", "completed", "interrupted"] = "running"
    finished_revision: int | None = Field(default=None, ge=1)
    results: tuple[CheckResult, ...] = Field(default=(),max_length=MAX_CHECKS)

    @model_validator(mode="after")
    def coherent(self):
        if self.status == "completed":
            expected = [(c.id,c.digest,c.kind) for c in self.checks]
            actual = [(r.id,r.digest,r.kind) for r in self.results]
            if expected != actual or not self.finished_revision:
                raise ValueError("Check results do not match reservation")
        elif self.results or self.finished_revision is not None:
            raise ValueError("Only completed check runs have result receipts")
        return self

    @property
    def passed(self):
        return self.status == "completed" and all(r.outcome == "passed" for r in self.results)
