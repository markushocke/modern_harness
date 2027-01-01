"""Owner-scoped measurements of current artifacts, inside the existing nono session.

Fixed recipes or bounded adaptive HTML plans; only owner-approved tool aliases. No new host IPC, no shell
via this API, no browser installation, and no new grants. Output is bounded
and metadata-only; never elevated to host/owner evidence.
"""
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
import tempfile
import time
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .check_contracts import CheckDescriptor, CheckId, CheckResult, Method, MAX_CHECKS, ADAPTIVE_VISUAL_ID, ADAPTIVE_VISUAL_SECONDS
from .semantic_contracts import SemanticSpec, Alias, MAX_TEXT_BYTES
from .visual_capture import input_digest, relative_path, read_regular
from .verification import execute, succeeded, junit_counts
from .project_tools import TOOL_NAMES, resolve_tools

MAX_CONFIG = 48_000
MAX_RUN_SECONDS = 240


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Recipe(Strict):
    id: CheckId
    methods: tuple[Method, ...] = Field(min_length=1,max_length=5)
    phase: Literal["milestone","final"] = "milestone"
    inputs: tuple[str, ...] = Field(min_length=1,max_length=32)
    timeout_seconds: int = Field(default=60,ge=1,le=180)

    @model_validator(mode="after")
    def common(self):
        if len(set(self.methods)) != len(self.methods) or len(set(self.inputs)) != len(self.inputs):
            raise ValueError("Duplicate check methods or inputs")
        for value in self.inputs:
            relative_path(value)
        return self


class CommandRecipe(Recipe):
    kind: Literal["command"]
    tool: str
    args: tuple[str, ...] = Field(default=(),max_length=40)
    junit: bool = False

    @model_validator(mode="after")
    def command(self):
        if self.tool not in TOOL_NAMES or self.tool == "chromium":
            raise ValueError("Select an approved non-browser tool alias")
        if any(not v or len(v)>1000 or any(ord(c)<32 for c in v) for v in self.args):
            raise ValueError("Invalid fixed check arguments")
        if self.args.count("{junit}") != int(self.junit) or any("{junit}" in x and x!="{junit}" for x in self.args):
            raise ValueError("JUnit checks need one standalone report placeholder")
        return self


class BrowserRecipe(Recipe):
    kind: Literal["browser"]
    entry: str = "index.html"
    times_ms: tuple[int, ...] = Field(default=(0,1000,2000),min_length=1,max_length=8)
    width: int = Field(default=1024,ge=320,le=1600)
    height: int = Field(default=768,ge=240,le=1200)
    require_webgl: bool = False
    max_loop_mae: float | None = Field(default=None,ge=0,le=1,allow_inf_nan=False)
    min_motion_fraction: float | None = Field(default=None,gt=0,le=1,allow_inf_nan=False)

    @model_validator(mode="after")
    def timeline(self):
        relative_path(self.entry)
        if self.entry not in self.inputs or Path(self.entry).suffix.lower() not in (".html",".htm"):
            raise ValueError("Browser entry must be an enrolled HTML input")
        if tuple(sorted(set(self.times_ms))) != self.times_ms or any(t<0 or t>60000 for t in self.times_ms):
            raise ValueError("Use distinct increasing capture times up to 60000 ms")
        if self.max_loop_mae is not None and (len(self.times_ms)<2 or self.times_ms[0]!=0):
            raise ValueError("Loop comparison requires capture at zero and the intended loop endpoint")
        if self.min_motion_fraction is not None and len(self.times_ms)<3:
            raise ValueError("Motion check requires at least three captures")
        return self


class SemanticRecipe(Recipe):
    kind: Literal["semantic"]
    text_inputs: tuple[str,...] = Field(default=(),max_length=4)
    entry: str | None = None
    times_ms: tuple[int,...] = Field(default=(),max_length=3)
    vision_alias: Alias | None = None
    width: int = Field(default=1024,ge=320,le=1600)
    height: int = Field(default=768,ge=240,le=1200)

    @property
    def semantic_spec(self):
        return SemanticSpec(text_count=len(self.text_inputs),times_ms=self.times_ms,
                            vision_alias=self.vision_alias,timeout_seconds=self.timeout_seconds)

    @model_validator(mode="after")
    def evidence(self):
        if (len(set(self.text_inputs))!=len(self.text_inputs) or not set(self.text_inputs)<=set(self.inputs)
                or set(self.methods)-{"visual","inspection","functional"}):
            raise ValueError("Semantic review requires enrolled text inputs and reviewable methods")
        spec=self.semantic_spec
        if bool(self.entry)!=bool(spec.times_ms) or ("visual" in self.methods and not self.entry):
            raise ValueError("Visual review requires a capture and explicit vision alias")
        if self.entry is not None and (self.entry not in self.inputs or Path(self.entry).suffix.lower() not in (".html",".htm")):
            raise ValueError("Semantic capture entry must be an enrolled HTML input")
        return self


CheckRecipe = Annotated[CommandRecipe | BrowserRecipe | SemanticRecipe,Field(discriminator="kind")]


class CheckPolicy(Strict):
    recipes: tuple[CheckRecipe, ...] = Field(default=(),max_length=MAX_CHECKS)

    @model_validator(mode="after")
    def bounded(self):
        if sum(r.kind=="semantic" for r in self.recipes)>1:
            raise ValueError("Enroll at most one semantic recipe per project")
        if len({r.id for r in self.recipes}) != len(self.recipes):
            raise ValueError("Duplicate check identity")
        if sum(r.timeout_seconds for r in self.recipes)>MAX_RUN_SECONDS:
            raise ValueError("Combined check time budget exceeds 240 seconds")
        if len(self.model_dump_json().encode())>MAX_CONFIG:
            raise ValueError("Check policy too large")
        return self


class ResolvedCheck(Strict):
    recipe: CheckRecipe
    executable: str | None
    descriptor: CheckDescriptor

    @model_validator(mode="after")
    def bind(self):
        needs_tool=self.recipe.kind!="semantic" or self.recipe.entry is not None
        if (needs_tool and (not self.executable or not Path(self.executable).is_absolute()) or
                not needs_tool and self.executable is not None or describe(self.recipe,self.executable)!=self.descriptor):
            raise ValueError("Check recipe identity mismatch")
        return self


class AdaptiveVisualPlan(Strict):
    """Agent-selected local artifact and observations, never commands or permissions."""
    entry: str
    inputs: tuple[str, ...] = Field(min_length=1, max_length=32)
    times_ms: tuple[int, ...] = Field(min_length=1, max_length=3)
    width: int = Field(default=1024, ge=320, le=1600)
    height: int = Field(default=768, ge=240, le=1200)

    @model_validator(mode="after")
    def bounded(self):
        for name in self.inputs:
            relative_path(name)
        if self.entry not in self.inputs or Path(self.entry).suffix.lower() not in (".html", ".htm"):
            raise ValueError("Select an HTML entry within the explicit local input manifest")
        if len(set(self.inputs)) != len(self.inputs):
            raise ValueError("Duplicate visual input")
        if tuple(sorted(set(self.times_ms))) != self.times_ms or any(t < 0 or t > 60000 for t in self.times_ms):
            raise ValueError("Select one to three distinct increasing times within 0..60000 ms")
        return self


class AdaptiveVisualRuntime(Strict):
    alias: Alias
    chromium: str

    @model_validator(mode="after")
    def approved_path(self):
        if not Path(self.chromium).is_absolute():
            raise ValueError("Approved Chromium executable must be absolute")
        return self

    def bind(self, plan):
        recipe = SemanticRecipe(id=ADAPTIVE_VISUAL_ID, kind="semantic", methods=("visual",),
            inputs=plan.inputs, entry=plan.entry, times_ms=plan.times_ms, width=plan.width,
            height=plan.height, vision_alias=self.alias, timeout_seconds=ADAPTIVE_VISUAL_SECONDS)
        return ResolvedCheck(recipe=recipe, executable=self.chromium, descriptor=describe(recipe,self.chromium))


class ResolvedPolicy(Strict):
    checks: tuple[ResolvedCheck, ...] = Field(default=(),max_length=MAX_CHECKS)
    adaptive: AdaptiveVisualRuntime | None = None

    @model_validator(mode="after")
    def bounded(self):
        CheckPolicy(recipes=tuple(v.recipe for v in self.checks))
        if self.adaptive and (len(self.checks)>=MAX_CHECKS
                or any(c.recipe.kind=="semantic" or c.recipe.id==ADAPTIVE_VISUAL_ID for c in self.checks)
                or sum(c.recipe.timeout_seconds for c in self.checks)+ADAPTIVE_VISUAL_SECONDS>MAX_RUN_SECONDS):
            raise ValueError("Adaptive review needs one free semantic slot and 150 seconds in the suite budget")
        if len(self.model_dump_json().encode())>MAX_CONFIG:
            raise ValueError("Resolved check policy too large")
        return self

    @property
    def descriptors(self):
        return tuple(v.descriptor for v in self.checks)


def describe(recipe, executable):
    # Only the digest of the local recipe and tool path enters the gateway.
    raw=json.dumps({"recipe":recipe.model_dump(mode="json"),"executable":executable},
                   sort_keys=True,separators=(",",":")).encode()
    return CheckDescriptor(id=recipe.id,kind=recipe.kind,methods=recipe.methods,phase=recipe.phase,digest=sha256(raw).hexdigest(),
                           semantic=recipe.semantic_spec if recipe.kind=="semantic" else None)


def resolve(policy, tools, *, goal_workflow, browser_check, adaptive_vision_alias=None):
    if policy.recipes and not goal_workflow:
        raise ValueError("Enable goal_workflow before enrolling iteration checks")
    found=[]
    for recipe in policy.recipes:
        if recipe.id==ADAPTIVE_VISUAL_ID:
            raise ValueError("Adaptive visual identity is reserved")
        if recipe.kind=="semantic" and not recipe.entry:
            found.append(ResolvedCheck(recipe=recipe,executable=None,descriptor=describe(recipe,None)))
            continue
        alias = "chromium" if recipe.kind in ("browser","semantic") else recipe.tool
        if recipe.kind in ("browser","semantic") and not browser_check:
            raise ValueError("Browser iteration checks require browser_check")
        if alias not in tools:
            raise ValueError("Iteration check tool is not approved for this project: "+alias)
        # Exact already owner-selected tool installation, not agent PATH lookup.
        path=resolve_tools({alias:tools[alias]})[alias]
        found.append(ResolvedCheck(recipe=recipe,executable=str(path),descriptor=describe(recipe,str(path))))
    adaptive=None
    if adaptive_vision_alias:
        if not (goal_workflow and browser_check and "chromium" in tools):
            raise ValueError("Adaptive vision requires approved Chromium and the browser/goal capabilities")
        adaptive=AdaptiveVisualRuntime(alias=adaptive_vision_alias,
            chromium=str(resolve_tools({"chromium":tools["chromium"]})["chromium"]))
    return ResolvedPolicy(checks=tuple(found),adaptive=adaptive)


def safe_env(folder):
    # Credential-free child environment. The actual filesystem and network
    # boundary is the already-running nono, not environment filtering.
    env={k:v for k,v in os.environ.items() if k in ("PATH","LANG","LC_ALL","LC_CTYPE","HARNESS_TOOL_EVENTS",
                    "HARNESS_PROJECT_RUNTIME","HARNESS_PROJECT_SESSION_ID")}
    env.update(HOME=str(folder),XDG_CACHE_HOME=str(folder),XDG_CONFIG_HOME=str(folder),
               XDG_DATA_HOME=str(folder),XDG_STATE_HOME=str(folder),XDG_RUNTIME_DIR=str(folder),
               TMPDIR=str(folder),NPM_CONFIG_OFFLINE="true",NPM_CONFIG_IGNORE_SCRIPTS="true",PIP_NO_INDEX="1")
    from .tool_telemetry import trace_headers
    trace=trace_headers()
    if trace:
        env.update(HARNESS_CHECK_TRACE=trace["X-Harness-Trace"],HARNESS_CHECK_PARENT=trace["X-Harness-Parent-Span"])
    return env


def image_metrics(root, times, width, height):
    """Fixed-camera RGB comparisons; no semantic/physics inference."""
    import io
    from PIL import Image, ImageChops
    manifest=json.loads(read_regular(root,"capture.json",64_000))
    if (manifest.get("schema")!=1 or manifest.get("clock")!="playwright_virtual_time" or
            manifest.get("functional_animation_verified") is not False or type(manifest.get("webgl_available")) is not bool):
        raise ValueError("Unexpected capture manifest")
    rows=manifest["captures"]
    if len(rows)!=len(times):
        raise ValueError("Incomplete captures")
    images=[]
    for i,(row,t) in enumerate(zip(rows,times,strict=True),1):
        name=f"view-{i}.png"
        raw=read_regular(root,name,8*1024*1024)
        if row.get("file")!=name or row.get("time_ms")!=t or sha256(raw).hexdigest()!=row.get("sha256"):
            raise ValueError("Capture identity mismatch")
        try:
            with Image.open(io.BytesIO(raw)) as im:
                if im.format!="PNG" or im.size!=(width,height):
                    raise ValueError("Unexpected capture dimensions")
                images.append(im.convert("RGB"))
        except Image.DecompressionBombError as exc:
            raise ValueError("Oversized capture image") from exc
    def diff(a,b):
        d=ImageChops.difference(a,b)
        hist=d.histogram()
        mean=sum((i%256)*v for i,v in enumerate(hist))/(3*width*height*255)
        # A pixel is moving if any channel differs by more than 8/255.
        r,g,b=d.split()
        mx=ImageChops.lighter(ImageChops.lighter(r,g),b)
        fraction=sum(mx.histogram()[9:])/(width*height)
        return round(mean,6),round(fraction,6)
    loop=diff(images[0],images[-1])[0] if len(images)>1 else None
    # The interior samples must change; an endpoint jump alone is not motion.
    motion=max((diff(images[0],im)[1] for im in (images[1:-1] if len(images)>2 else images[1:])),default=0.0)
    return {"webgl":manifest["webgl_available"],"loop_mae":loop,"motion_fraction":motion,
            "execution_digest":sha256(json.dumps(manifest,sort_keys=True,separators=(",",":")).encode()).hexdigest()}


def run_check(item,root,*,semantic=None,run_id=None):
    from .tool_telemetry import observe
    with observe("verification","check") as span:
        value=_run_semantic(item,root,semantic,run_id) if item.recipe.kind=="semantic" else _run_check(item,root)
        span["outcome"]="completed" if value.outcome=="passed" else "failed" if value.outcome=="failed" else "incomplete"
        return value


def _run_check(item, root):
    recipe=item.recipe
    start=time.monotonic()
    fields={"id":recipe.id,"digest":item.descriptor.digest,"kind":recipe.kind}
    def result(outcome,reason,**data):
        return CheckResult(**fields,outcome=outcome,reason=reason,
                           duration_ms=min(3_600_000,int((time.monotonic()-start)*1000)),**data)
    try:
        before=input_digest(root,recipe)
    except (OSError,ValueError):
        return result("incomplete","input_unavailable")
    try:
        with tempfile.TemporaryDirectory(prefix=".harness-check-",dir=root) as work:
            folder=Path(work)
            env=safe_env(folder)
            if recipe.kind=="command":
                junit=folder/"junit.xml"
                argv=[item.executable,*[str(junit) if a=="{junit}" else a for a in recipe.args]]
                execution=execute(argv,root,recipe.timeout_seconds,max_output=2*1024*1024,env=env)
                meta={"exit_code":execution.get("exit_code"),"execution_digest":execution["output_sha256"]}
                reason="completed" if succeeded(execution) else ("timeout" if execution["termination"]=="timeout" else
                    "budget" if execution["termination"]=="output_limit" else "execution_unavailable" if execution["termination"] else "exit_nonzero")
                if recipe.junit:
                    try:
                        counts=junit_counts(junit)
                        meta.update({k:counts[k] for k in ("tests","failures","errors","skipped")})
                        meta["execution_digest"]=sha256((meta["execution_digest"]+counts["junit_sha256"]).encode()).hexdigest()
                        if reason in ("completed","exit_nonzero") and (not counts["tests"] or any(counts[k] for k in ("failures","errors","skipped"))):
                            reason="junit_failed"
                    except (ValueError,OSError):
                        if reason=="completed":
                            reason="junit_missing"
            else:
                argv=[sys.executable,"-I","-m","modern_harness.html_capture",recipe.entry,str(folder),
                      "--browser-executable",item.executable,"--deterministic","--width",str(recipe.width),
                      "--height",str(recipe.height),"--times-ms",*map(str,recipe.times_ms)]
                execution=execute(argv,root,recipe.timeout_seconds,max_output=2*1024*1024,env=env,telemetry_component="browser")
                meta={"exit_code":execution.get("exit_code"),"execution_digest":execution["output_sha256"]}
                reason="timeout" if execution["termination"]=="timeout" else "capture_failed"
                if reason=="capture_failed" and not succeeded(execution):
                    try:
                        failure=json.loads(read_regular(folder,"capture-failure.json",512))
                        if failure.get("reason") in ("browser_missing","browser_launch_failed","browser_navigation_failed",
                                                       "browser_page_failed","browser_snapshot_failed"):
                            reason=failure["reason"]
                    except (ValueError,OSError,TypeError,AttributeError):
                        pass
                if succeeded(execution):
                    try:
                        meta.update(image_metrics(folder,recipe.times_ms,recipe.width,recipe.height))
                        reason=("webgl_missing" if recipe.require_webgl and not meta["webgl"] else
                                "loop_difference" if recipe.max_loop_mae is not None and meta["loop_mae"]>recipe.max_loop_mae else
                                "motion_missing" if recipe.min_motion_fraction is not None and meta["motion_fraction"]<recipe.min_motion_fraction else
                                "completed")
                    except (ValueError,OSError,KeyError,TypeError):
                        reason="invalid_capture"
            # Every passing result is bound to the exact enrolled inputs and
            # never re-used after an attempted subsequent edit.
            try:
                unchanged=input_digest(root,recipe)==before
            except (OSError,ValueError):
                unchanged=False
            if not unchanged:
                return result("incomplete","input_changed")
            if reason=="completed":
                return result("passed",reason,snapshot=before,**meta)
            failed=reason in ("exit_nonzero","junit_failed","webgl_missing","loop_difference","motion_missing")
            return result("failed" if failed else "incomplete",reason,snapshot=before,**meta)
    except (ValueError,OSError,KeyError,TypeError,RuntimeError):
        return result("incomplete","execution_unavailable")


def run_reserved(policy, descriptors, root, *, semantic=None, run_id=None):
    by_id={v.descriptor.id:v for v in policy.checks}
    if any(d.id not in by_id or by_id[d.id].descriptor!=d for d in descriptors):
        raise ValueError("Reserved check is not in the owner-enrolled policy")
    results=[]
    for d in descriptors:
        item=by_id[d.id]
        if d.id==ADAPTIVE_VISUAL_ID:
            results.append(run_adaptive_snapshot(item,root,semantic=semantic,run_id=run_id))
        else:
            results.append(run_check(item,root,semantic=semantic,run_id=run_id))
    # A later recipe may modify files checked by an earlier one. Recheck
    # every observed snapshot after the entire suite before advancing.
    for index,value in enumerate(results):
        if value.snapshot is None:
            continue
        try:
            unchanged=input_digest(root,by_id[value.id].recipe)==value.snapshot
        except (OSError,ValueError):
            unchanged=False
        if not unchanged:
            results[index]=CheckResult(id=value.id,digest=value.digest,kind=value.kind,
                outcome="incomplete",reason="input_changed",duration_ms=value.duration_ms)
    return tuple(results)


def run_adaptive_snapshot(item, root, *, semantic, run_id):
    """Render a fresh copy of the exact manifest; never the mutable live tree."""
    def incomplete(reason):
        return CheckResult(id=item.descriptor.id,digest=item.descriptor.digest,kind="semantic",
                           outcome="incomplete",reason=reason,duration_ms=0)
    recipe=item.recipe
    try:
        before=input_digest(root,recipe)
        with tempfile.TemporaryDirectory(prefix=".harness-snapshot-",dir=root) as work:
            snapshot=Path(work)/"artifact"
            snapshot.mkdir(mode=0o700)
            budget=32*1024*1024
            for name in recipe.inputs:
                raw=read_regular(root,name,min(8*1024*1024,budget))
                budget-=len(raw)
                dest=snapshot/name
                dest.parent.mkdir(parents=True,exist_ok=True)
                dest.write_bytes(raw)
            if input_digest(snapshot,recipe)!=before or input_digest(root,recipe)!=before:
                return incomplete("input_changed")
            result=run_check(item,snapshot,semantic=semantic,run_id=run_id)
            if input_digest(snapshot,recipe)!=before or input_digest(root,recipe)!=before:
                return incomplete("input_changed")
            return result
    except (OSError,ValueError):
        return incomplete("input_unavailable")


def _run_semantic(item,root,review,run_id):
    """Gather only fixed owner-enrolled evidence, then call the scoped reviewer."""
    import base64
    import httpx
    from .semantic_review import ReviewRequest,TextEvidence
    from .artifact_review import CaptureView
    from .research import decode_media
    recipe=item.recipe
    start=time.monotonic()
    def result(outcome,reason,**meta):
        return CheckResult(id=recipe.id,digest=item.descriptor.digest,kind="semantic",outcome=outcome,reason=reason,
                           duration_ms=min(3_600_000,int((time.monotonic()-start)*1000)),**meta)
    if review is None or run_id is None:
        return result("incomplete","semantic_unavailable")
    def remaining():
        return recipe.timeout_seconds-(time.monotonic()-start)
    try:
        before=input_digest(root,recipe)
        texts=[]; budget=MAX_TEXT_BYTES
        for name in recipe.text_inputs:
            raw=read_regular(root,name,budget)
            budget-=len(raw)
            texts.append(TextEvidence(digest=sha256(raw).hexdigest(),text=raw.decode("utf-8")))
    except (ValueError,OSError):
        return result("incomplete","input_unavailable")
    try:
        views=[]
        if recipe.entry:
            with tempfile.TemporaryDirectory(prefix=".harness-check-",dir=root) as work:
                folder=Path(work)
                if remaining()<1:
                    return result("incomplete","timeout")
                argv=[sys.executable,"-I","-m","modern_harness.html_capture",recipe.entry,str(folder),
                      "--browser-executable",item.executable,"--deterministic","--width",str(recipe.width),
                      "--height",str(recipe.height),"--times-ms",*map(str,recipe.times_ms)]
                execution=execute(argv,root,max(1,int(remaining())),max_output=2*1024*1024,env=safe_env(folder),telemetry_component="browser")
                if not succeeded(execution):
                    reason="timeout" if execution["termination"]=="timeout" else "capture_failed"
                    try:
                        details=json.loads(read_regular(folder,"capture-failure.json",512))
                        if reason!="timeout" and details.get("reason") in ("browser_missing","browser_launch_failed","browser_navigation_failed","browser_page_failed","browser_snapshot_failed"):
                            reason=details["reason"]
                    except (ValueError,OSError,AttributeError,TypeError):
                        pass
                    return result("incomplete",reason)
                # Verify timeline manifest and image identities/dimensions. No
                # arbitrary agent-supplied path, no silent reuse of old views.
                image_metrics(folder,recipe.times_ms,recipe.width,recipe.height)
                manifest=json.loads(read_regular(folder,"capture.json",64_000))
                for i,row in enumerate(manifest["captures"],1):
                    if remaining()<1:
                        return result("incomplete","timeout")
                    raw=read_regular(folder,f"view-{i}.png",8*1024*1024)
                    if sha256(raw).hexdigest()!=row["sha256"]:
                        raise ValueError("Semantic view changed")
                    media=decode_media(raw,"image/png")
                    views.append(CaptureView(**media,digest=sha256(base64.b64decode(media["data"],validate=True)).hexdigest()))
        if before!=input_digest(root,recipe):
            return result("incomplete","input_changed")
        if remaining()<1:
            return result("incomplete","timeout")
        payload=ReviewRequest(run_id=run_id,check_id=recipe.id,snapshot=before,texts=tuple(texts),views=tuple(views))
        record=review(payload,remaining())
        if (record.start.run_id!=run_id or record.start.check_id!=recipe.id or not record.finish or
                record.start.snapshot!=before or record.start.evidence_digest!=payload.evidence_digest):
            raise ValueError("Semantic review response binding mismatch")
        if before!=input_digest(root,recipe):
            return result("incomplete","input_changed")
        outcome,reason=record.outcome
        return result(outcome,reason,snapshot=before,execution_digest=record.digest)
    except (ValueError,OSError,TypeError,KeyError,AttributeError,RuntimeError,httpx.HTTPError):
        return result("incomplete","semantic_unavailable")
