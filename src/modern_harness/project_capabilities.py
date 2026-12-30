"""Owner-selected project capabilities narrow the canonical deployment.

No arbitrary executable, endpoint, package installation, sandbox or secret
override is accepted in the project registry.
"""
from pathlib import Path
from pydantic import BaseModel, ConfigDict, model_validator


class Capabilities(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    watch_files: bool | None = None
    task_context: bool | None = None
    code_graph: bool | None = None
    semantic_navigation: bool | None = None
    session_memory: bool | None = None
    public_research: bool | None = None
    live_research: bool | None = None
    deep_research: bool | None = None
    visual_research: bool | None = None
    artifact_review: bool | None = None
    learning: bool | None = None
    notes: bool = True
    lifecycle: bool | None = None
    browser_check: bool = True

    @model_validator(mode="after")
    def dependencies(self):
        for parent, children in (
            ("lifecycle", ("live_research", "deep_research", "visual_research", "artifact_review")),
            ("public_research", ("live_research", "deep_research", "visual_research", "artifact_review")),
            ("live_research", ("deep_research", "visual_research", "artifact_review")),
            ("deep_research", ("visual_research", "artifact_review")),
            ("visual_research", ("artifact_review",)),
        ):
            if getattr(self, parent) is False and any(getattr(self, name) is True for name in children):
                raise ValueError(f"{parent} is disabled but a dependent capability is enabled")
        if self.browser_check is False and self.artifact_review is True:
            raise ValueError("Artifact review requires browser_check")
        return self


def choose(value, available, name):
    if value is True and not available:
        raise ValueError(f"Capability {name} is not available in the approved deployment")
    return bool(available and value is not False)


def project_config(cfg, project):
    """Apply one immutable selection before creating any session or sandbox."""
    policy = project.capabilities
    cfg = cfg.model_copy(deep=True)
    intel = cfg.intelligence
    life = intel.lifecycle
    selection = project.selection()
    roots = {c.root for c in selection.checkouts}
    life.projects = [p for p in life.projects if Path(p.root).resolve() in roots]
    plain = any(not (c.root / ".git").exists() for c in selection.checkouts)
    if plain and any(p.graph or p.verification for p in life.projects):
        raise ValueError("Git-specific verification/graph recipe needs a Git checkout")
    for name in ("semantic_navigation", "session_memory"):
        available = getattr(intel, name)
        if name == "semantic_navigation" and plain:
            available = None
        if not choose(getattr(policy, name), available is not None, name):
            setattr(intel, name, None)
    for name in ("watch_files", "task_context", "code_graph", "learning", "public_research"):
        available = getattr(intel, name)
        if name == "code_graph" and plain:
            available = False
        if name == "watch_files":
            available = available and intel.auto_index
        setattr(intel, name, choose(getattr(policy, name), available, name))
    life.enabled = choose(policy.lifecycle, life.enabled, "lifecycle")
    if not life.enabled or not intel.public_research:
        life.research = None
    if not intel.code_graph:
        for recipe in life.projects:
            recipe.graph = None
    if not intel.learning:
        life.learn_on_exit = False
    from .lifecycle_config import selected_live_policy
    live = selected_live_policy(life, selection)
    if not choose(policy.live_research, live is not None, "live_research"):
        if life.research:
            life.research.live = None
            if not (life.research.sources or life.research.topics):
                life.research = None
        live = None
    if not choose(policy.deep_research, bool(live and live.deep), "deep_research") and live:
        live.deep = None
        live.timeout_seconds = min(live.timeout_seconds, 90)
    if not choose(policy.visual_research, bool(live and live.deep and live.deep.visual), "visual_research") and live and live.deep:
        live.deep.visual = None
    from .lifecycle_config import selected_visual_capture
    artifact = choose(policy.artifact_review, selected_visual_capture(life, selection) is not None, "artifact_review")
    if not artifact and live and live.deep and live.deep.visual:
        live.deep.visual.review_artifacts = False
    # Standalone offline capture remains independent from public visual research.
    if not policy.browser_check:
        if live and live.deep and live.deep.visual:
            live.deep.visual.review_artifacts = False
        artifact = False
    summary = {name: bool(getattr(intel,name)) for name in
               ("watch_files","task_context","code_graph","learning","public_research",
                "session_memory","semantic_navigation")}
    summary.update(lifecycle=life.enabled, live_research=live is not None,
                   deep_research=bool(live and live.deep), visual_research=bool(live and live.deep and live.deep.visual),
                   artifact_review=artifact, notes=policy.notes, browser_check=policy.browser_check)
    return cfg, summary
