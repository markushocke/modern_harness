"""Owner-selected project capabilities narrow the canonical deployment.

No arbitrary executable, endpoint, installation command, sandbox or secret
override is accepted. Tools and public package sources narrow owner approval.
"""
from pathlib import Path
from pydantic import BaseModel, ConfigDict, Field, model_validator, field_validator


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
    goal_workflow: bool = False
    adaptive_visual: bool = False
    tools: list[str] | None = None
    package_sources: list[str] = Field(default_factory=list)

    @field_validator("tools", "package_sources")
    @classmethod
    def known_names(cls, values, info):
        from .project_tools import TOOL_NAMES, PACKAGE_SOURCES
        allowed = TOOL_NAMES if info.field_name == "tools" else PACKAGE_SOURCES
        if values is not None and (not set(values) <= allowed or len(values) != len(set(values))):
            raise ValueError("Unknown or duplicate capability selector")
        return values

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
        if self.adaptive_visual and not (self.goal_workflow and self.browser_check):
            raise ValueError("Adaptive visual checks require goal_workflow and browser_check")
        return self


def choose(value, available, name):
    if value is True and not available:
        raise ValueError(f"Capability {name} is not available in the approved deployment")
    return bool(available and value is not False)


def project_config(cfg, project):
    """Apply one immutable selection before creating any session or sandbox."""
    policy = project.capabilities
    if policy.goal_workflow and not cfg.server.intelligence:
        raise ValueError("Goal workflow requires the scoped Intelligence Gateway")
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
    selected_tools = set(cfg.agent.tools) if policy.tools is None else set(policy.tools)
    if not selected_tools <= set(cfg.agent.tools):
        raise ValueError("Project tools must be a subset of owner-approved [agent.tools]")
    if not set(policy.package_sources) <= set(cfg.agent.package_sources):
        raise ValueError("Public package sources must be approved by both deployment and project")
    cfg.agent.tools = {name: path for name, path in cfg.agent.tools.items() if name in selected_tools}
    cfg.agent.package_sources = tuple(policy.package_sources)
    summary = {name: bool(getattr(intel,name)) for name in
               ("watch_files","task_context","code_graph","learning","public_research",
                "session_memory","semantic_navigation")}
    from .iteration_checks import resolve
    resolved=resolve(project.checks,cfg.agent.tools,goal_workflow=policy.goal_workflow,browser_check=policy.browser_check,
                     adaptive_vision_alias=cfg.server.model if policy.adaptive_visual else None)
    summary.update(adaptive_visual=policy.adaptive_visual, goal_checks=[d.model_dump(mode="json") for d in resolved.descriptors])
    summary.update(lifecycle=life.enabled, live_research=live is not None,
                   deep_research=bool(live and live.deep), visual_research=bool(live and live.deep and live.deep.visual),
                   artifact_review=artifact, notes=policy.notes, browser_check=policy.browser_check, goal_workflow=policy.goal_workflow,
                   tools=sorted(cfg.agent.tools), package_sources=list(cfg.agent.package_sources))
    return cfg, summary
