"""Host-owned configuration for the opt-in knowledge lifecycle."""
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .verification import VerificationSpec
from .visual_capture import VisualCaptureSpec


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class GraphBuildSpec(Strict):
    producer: str
    producer_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    converter: str
    converter_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    producer_args: list[str] = Field(min_length=1, max_length=50)
    timeout_seconds: int = Field(default=900, ge=1, le=3600)

    @field_validator("producer", "converter")
    @classmethod
    def absolute_executable(cls, value):
        path = Path(value).expanduser()
        if not path.is_absolute():
            raise ValueError("Graph tools must have absolute executable paths")
        return str(path)

    @field_validator("producer_args")
    @classmethod
    def fixed_args(cls, values):
        if any(not x or len(x) > 4096 or "\0" in x for x in values):
            raise ValueError("Invalid graph producer argv")
        if sum(x.count("{index}") for x in values) != 1:
            raise ValueError("Graph producer_args must include one {index} output placeholder")
        return values


class ProjectLifecycle(Strict):
    root: str
    verification: VerificationSpec | None = None
    visual_capture: VisualCaptureSpec | None = None
    graph: GraphBuildSpec | None = None
    allow_live_research: bool = True  # global opt-in still required; false vetoes entire workspace

    @field_validator("root")
    @classmethod
    def absolute_root(cls, value):
        path = Path(value).expanduser()
        if not path.is_absolute():
            raise ValueError("Lifecycle project root must be absolute")
        return str(path)


class ResearchSource(Strict):
    url: str = Field(max_length=2048)
    license: str = Field(min_length=1, max_length=500)

    @field_validator("url")
    @classmethod
    def public_only(cls, value):
        from .research import public_url
        public_url(value)
        # A fixed URL must not carry a user/model search query or private data.
        if urlsplit(value).query:
            raise ValueError("Automated research requires a fixed URL without query parameters")
        return value

    @field_validator("license")
    @classmethod
    def license_review(cls, value):
        if not value.strip():
            raise ValueError("Operator-reviewed storage permission required")
        return value


class ResearchTopic(Strict):
    id: str = Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$")
    query: str = Field(min_length=1, max_length=200)
    allowed: list[ResearchSource] = Field(min_length=1, max_length=8)
    max_documents: int = Field(default=2, ge=1, le=5)
    prefetch: bool = False
    # Literal topic matching is optional, separate from the public query.
    # An empty list means no automatic gateway-initiated research.
    gateway_triggers: list[str] = Field(default_factory=list, max_length=8)

    @field_validator("gateway_triggers")
    @classmethod
    def bounded_triggers(cls, values):
        if any(not 3 <= len(term.strip()) <= 80 or term.strip() != term for term in values):
            raise ValueError("Gateway topic triggers must contain 3..80 trimmed characters")
        if len({term.casefold() for term in values}) != len(values):
            raise ValueError("Duplicate gateway topic trigger")
        return values

    @field_validator("query")
    @classmethod
    def fixed_public_query(cls, value):
        from .research import public_query
        return public_query(value)


class ResearchAnalysis(Strict):
    # A single bounded research operation can use additional searches, charged
    # to the same session attempt budget and total deadline as its first search.
    max_rounds: int = Field(default=2, ge=1, le=2)
    max_claims: int = Field(default=3, ge=1, le=4)


class VisualResearch(Strict):
    # Explicitly qualified local vision route; no automatic cloud fallback.
    model_alias: str = Field(min_length=1, max_length=200)
    max_topics: int = Field(default=2, ge=1, le=4)
    max_images_per_topic: int = Field(default=2, ge=1, le=3)
    # Private artifacts flow only to the explicitly qualified local vision route.
    # A separate enrolled worker capture spec and scope grant are also required.
    review_artifacts: bool = False
    max_review_rounds: int = Field(default=3, ge=1, le=4)

    @model_validator(mode="after")
    def review_limits(self):
        if self.review_artifacts and self.max_images_per_topic < 2:
            raise ValueError("Artifact review requires at least two reference images")
        return self


class DeepResearch(Strict):
    # Operator-qualified aliases only. Sending "high" is not proof of backend
    # compliance; establish capability on the actual local route before opt-in.
    model_aliases: list[str] = Field(min_length=1, max_length=16)
    max_topics: int = Field(default=6, ge=1, le=8)
    max_rounds_per_topic: int = Field(default=2, ge=1, le=3)
    max_model_calls: int = Field(default=26, ge=4, le=50)
    max_output_tokens: int = Field(default=4096, ge=1024, le=16384)
    max_claims_per_topic: int = Field(default=2, ge=1, le=4)
    # Re-check public indexed chunks before spending Internet search attempts.
    reuse_indexed: bool = True
    pdf_documents: bool = False
    visual: VisualResearch | None = None
    # Public model-derived labels/gaps/criteria may still reveal task details.
    # Durable outcome report storage requires a separate explicit opt-in.
    record_reports: bool = False

    @field_validator("model_aliases")
    @classmethod
    def qualified_aliases(cls, values):
        if (len(set(values)) != len(values) or any(
                not v or len(v) > 200 or v != v.strip() or any(ord(c) < 32 for c in v)
                for v in values)):
            raise ValueError("Invalid qualified research model aliases")
        return values


class LiveResearch(Strict):
    # Explicit acknowledgement: model-generated public queries may disclose
    # private concepts despite minimization/filtering. Leave absent for strict
    # private operation. No topic allowlist applies to live discovery.
    allow_model_query_disclosure: Literal[True]
    max_attempts_per_session: int = Field(default=6, ge=1, le=12)
    max_documents: int = Field(default=2, ge=1, le=3)
    timeout_seconds: int = Field(default=45, ge=5, le=900)
    private_terms: list[str] = Field(default_factory=list, max_length=32)
    # Optional permission to store full text, never a search restriction.
    retain: list[ResearchSource] = Field(default_factory=list, max_length=12)
    analysis: ResearchAnalysis | None = None
    deep: DeepResearch | None = None

    @model_validator(mode="after")
    def research_limits(self):
        if self.deep is None and self.timeout_seconds > 90:
            raise ValueError("Long research deadlines require explicit deep research")
        if self.deep is not None and self.analysis is not None:
            raise ValueError("Select comparative analysis or deep research, not both")
        if self.deep is not None and self.deep.max_topics > self.max_attempts_per_session:
            raise ValueError("Reserve at least one search attempt per deep research topic")
        return self

    @field_validator("private_terms")
    @classmethod
    def private_literals(cls, values):
        if any(not 2 <= len(v.strip()) <= 100 or v != v.strip() or "$" in v
               or any(ord(c) < 32 for c in v) for v in values):
            raise ValueError("Invalid private research term")
        return values


class ResearchLifecycle(Strict):
    broker: str = "http://127.0.0.1:8002"
    refresh_seconds: int = Field(default=86400, ge=3600, le=2592000)
    sources: list[ResearchSource] = Field(default_factory=list, max_length=12)
    topics: list[ResearchTopic] = Field(default_factory=list, max_length=8)
    live: LiveResearch | None = None

    @field_validator("broker")
    @classmethod
    def trusted_broker(cls, value):
        u = urlsplit(value)
        if u.scheme not in ("http", "https") or not u.hostname or u.username or u.password or u.query or u.fragment:
            raise ValueError("Expected trusted research broker URL")
        return value.rstrip("/")

    @model_validator(mode="after")
    def unique_sources(self):
        if not (self.sources or self.topics or self.live):
            raise ValueError("Configure an approved document, topic or opt-in live research")
        if len({t.id for t in self.topics}) != len(self.topics):
            raise ValueError("Duplicate curated research topic")
        if len({s.url for s in self.sources}) != len(self.sources):
            raise ValueError("Duplicate curated research URL")
        return self


class Lifecycle(Strict):
    enabled: bool = False
    learn_on_exit: bool = True
    prepare_serena: bool = True
    publish_outcomes: bool = False  # independent review credential on trusted host only
    max_learning_calls: int = Field(default=2, ge=1, le=6)
    max_sources_per_call: int = Field(default=6, ge=1, le=12)
    projects: list[ProjectLifecycle] = Field(default_factory=list, max_length=50)
    research: ResearchLifecycle | None = None

    @model_validator(mode="after")
    def unique_roots(self):
        roots = [Path(p.root).resolve() for p in self.projects]
        if len(set(roots)) != len(roots):
            raise ValueError("Duplicate lifecycle project root")
        return self

    def for_root(self, root):
        return next((p for p in self.projects if Path(p.root).resolve() == root), None)


def selected_live_policy(lifecycle, selection):
    if not lifecycle.enabled or not lifecycle.research or not lifecycle.research.live:
        return None
    for checkout in selection.checkouts:
        project = lifecycle.for_root(checkout.root)
        if project is not None and not project.allow_live_research:
            return None
    return lifecycle.research.live

def selected_visual_capture(lifecycle, selection):
    live = selected_live_policy(lifecycle, selection)
    if (not live or not live.deep or not live.deep.visual or not live.deep.visual.review_artifacts
            or selection.get().access != "write"):
        return None
    profile = lifecycle.for_root(selection.cwd)
    return profile.visual_capture if profile else None
