"""One managed session, bounded preparation and post-session maintenance.

The host owns the policy and report; an agent cannot choose host commands,
credentials, public requests, or review decisions. The worker's nono launcher
owns all code/build/compiler execution. A session is not a single model turn.
"""
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import uuid

from filelock import FileLock, Timeout

from .code_graph import MAX_BYTES, MAX_FILES, tracked, snapshot
from .indexer import eligible_source
from .workspaces import Selection
from .worker_agent import launch, managed_cache, validate_launch
from .project_runtime import state_dir, lifecycle_event


def now():
    return datetime.now(timezone.utc).isoformat()


def selected_id(selection):
    return hashlib.sha256(selection.encode().encode()).hexdigest()


def atomic_json(path, value):
    fd, filename = tempfile.mkstemp(prefix=".lifecycle-", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as stream:
            json.dump(value, stream, indent=2)
            stream.write("\n")
        os.replace(filename, path)
    finally:
        Path(filename).unlink(missing_ok=True)


class Report:
    def __init__(self, selection, folder):
        self.folder = folder
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.id = uuid.uuid4().hex
        self.path = folder / (self.id + ".json")
        self.latest = folder / ("latest-" + selected_id(selection) + ".json")
        self.data = {"schema": 1, "id": self.id, "workspace": selection.primary,
                     "started_at": now(), "state": "running", "selection_id": selected_id(selection), "stages": {}}
        self.save()

    def save(self):
        atomic_json(self.path, self.data)
        atomic_json(self.latest, {"id": self.id})

    def stage(self, name, fn):
        self.data["stages"][name] = {"status": "running", "started_at": now()}
        self.save()
        lifecycle_event(name, "started")
        print(f"Harness lifecycle: {name}", file=sys.stderr)
        try:
            result = fn()
        except Exception as exc:
            # Do not persist exception bodies containing source text, request
            # URLs, command output or credentials. Detailed logs remain local.
            self.data["stages"][name].update(status="failed", error=type(exc).__name__, completed_at=now())
            self.save()
            lifecycle_event(name, "failed")
            print(f"Harness lifecycle: {name} failed ({type(exc).__name__})", file=sys.stderr)
            return None
        status = ("failed" if isinstance(result, dict) and result.get("verified") is False else
                  "partial" if isinstance(result, dict) and result.get("failed", 0) else "ok")
        self.data["stages"][name].update(status=status, result=result, completed_at=now())
        self.save()
        lifecycle_event(name, status)
        return result

    def skip(self, name, reason):
        self.data["stages"][name] = {"status": "skipped", "reason": reason}
        self.save()
        lifecycle_event(name, "skipped")

    def finish(self, code, *, interrupted=False):
        self.data.update(state="interrupted" if interrupted else "completed",
                         completed_at=now(), exit_code=code)
        self.save()
        print(f"Harness lifecycle: report {self.path}", file=sys.stderr)


def latest_report(selection, folder=None):
    folder = Path(folder or state_dir() / "lifecycle")
    pointer = folder / ("latest-" + selected_id(selection) + ".json")
    if not pointer.exists():
        return {"state": "not_run"}
    value = json.loads(pointer.read_text())["id"]
    if not isinstance(value, str) or uuid.UUID(hex=value).hex != value:
        raise ValueError("Invalid lifecycle report id")
    return json.loads((folder / (value + ".json")).read_text())


def history(selection, folder=None, limit=25):
    from .outcomes import Outcome, summarize
    if not 1 <= limit <= 100:
        raise ValueError("History limit must be 1..100")
    folder = Path(folder or state_dir() / "lifecycle")
    entries = []
    # Reports are in host-owned service state, not the agent cache.
    paths = sorted(folder.glob("[0-9a-f]" * 32 + ".json"), key=lambda p: p.stat().st_mtime, reverse=True)
    for path in paths[:1000]:
        if path.is_symlink() or path.stat().st_size > 512_000:
            continue
        data = json.loads(path.read_text())
        if data.get("selection_id") != selected_id(selection) or "outcome" not in data:
            continue
        entries.append(Outcome.model_validate(data["outcome"]))
        if len(entries) >= limit:
            break
    return {"summary": summarize(entries), "items": [x.model_dump(mode="json") for x in entries],
            "note": "Up to 1000 recent local reports examined; verified tests apply to the observed snapshot only."}


def publish_outcome(cfg, outcome):
    import httpx
    from .credentials import load_key
    load_key("HARNESS_REVIEW_KEY")
    review = os.environ["HARNESS_REVIEW_KEY"]
    api = os.environ["HARNESS_API_KEY"]
    if review == api:
        raise ValueError("Independent review key required for outcome publication")
    with httpx.Client(timeout=15, trust_env=False, follow_redirects=False) as http:
        r = http.post(cfg.server.knowledge + "/intelligence/outcomes", headers={
            "Authorization": "Bearer " + api, "X-Harness-Review-Key": review}, json=outcome.model_dump(mode="json"))
        r.raise_for_status()
        return r.json()


def retry_outcomes(cfg, selection, folder, *, limit=3):
    """Retry only previously opted-in failed/interrupted publication attempts."""
    from .outcomes import Outcome
    attempts = failed = 0
    paths = sorted(folder.glob("[0-9a-f]" * 32 + ".json"), key=lambda p: p.stat().st_mtime, reverse=True)
    for path in paths[:1000]:
        if attempts >= limit:
            break
        if path.is_symlink() or path.stat().st_size > 512_000:
            continue
        data = json.loads(path.read_text())
        previous = data.get("stages", {}).get("publish_outcome", {})
        if (data.get("selection_id") != selected_id(selection) or "outcome" not in data
                or previous.get("status") not in ("failed", "running")):
            continue
        attempts += 1
        try:
            result = publish_outcome(cfg, Outcome.model_validate(data["outcome"]))
            previous.update(status="ok", result=result, completed_at=now())
            previous.pop("error", None)
        except Exception as exc:
            failed += 1
            previous.update(status="failed", error=type(exc).__name__, completed_at=now())
        atomic_json(path, data)
    return {"attempted": attempts, "failed": failed}


def source_fingerprints(selection):
    """Bounded raw-byte fingerprints, never run project code or a file parser on host.

    Match the existing ingestion policy and independently detect changes even if
    the agent already synced the index. Only eligible, tracked sources count.
    """
    sources = {}
    count = total = 0
    for checkout in selection.checkouts:
        if checkout.access != "write":
            continue
        paths = {}
        from .indexer import source_paths
        candidates = source_paths(checkout.root) if selection.plain and not (checkout.root / ".git").exists() else (
            checkout.root / relative for relative in tracked(checkout.root))
        for path in candidates:
            if not eligible_source(checkout.root, path):
                continue
            count += 1
            if count > MAX_FILES:
                raise ValueError("Lifecycle file budget exceeded")
            with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_size > 5_000_000:
                    raise ValueError("Source changed during fingerprinting")
                total += info.st_size
                if total > MAX_BYTES:
                    raise ValueError("Lifecycle byte budget exceeded")
                paths[str(path)] = hashlib.file_digest(stream, "sha256").hexdigest()
        sources[checkout.name] = paths
    return sources


def changed_sources(before, after):
    return {name: {"changed": sorted(path for path, digest in paths.items()
                                     if before.get(name, {}).get(path) != digest),
                   "removed": len(set(before.get(name, {})) - set(paths))}
            for name, paths in after.items()}


def change_counts(changes):
    return {name: {"changed": len(value["changed"]), "removed": value["removed"]}
            for name, value in changes.items()}


def prepare_navigation(cfg, selection):
    from .intelligence import validate_navigation
    spec = cfg.intelligence.semantic_navigation
    project = selection.cwd / ".serena/project.yml"
    if spec is None:
        return {"enabled": False, "reason": "Install and pin Serena once"}
    if cfg.intelligence.lifecycle.prepare_serena and not project.exists() and not project.is_symlink():
        if selection.get().access != "write" or not (selection.cwd / "compile_commands.json").is_file():
            raise ValueError("Serena project preparation needs a writable project and compilation database")
        if project.parent.is_symlink() or not project.parent.resolve().is_relative_to(selection.cwd):
            raise ValueError("Serena project directory leaves checkout")
        project.parent.mkdir(exist_ok=True)
        import yaml
        with project.open("x") as stream:
            yaml.safe_dump({"project_name": selection.primary, "language_servers": ["cpp"], "read_only": True}, stream)
    validate_navigation(spec, selection, managed_cache())
    return {"enabled": True}


def learn_changed(cfg, selection, changes):
    from .worker_mcp import WorkerKnowledge
    from .learning_extract import extract
    settings = cfg.intelligence.lifecycle
    calls = 0
    stored = []
    failures = 0
    remaining = sum(len(item["changed"]) for item in changes.values())
    for checkout in selection.checkouts:
        paths = changes.get(checkout.name, {}).get("changed", [])
        scope = Selection(checkout.name, selection.checkouts, selection.plain)
        for start in range(0, len(paths), settings.max_sources_per_call):
            if calls >= settings.max_learning_calls:
                return {"model_calls": calls, "stored": stored, "failed": failures, "unprocessed_sources": remaining}
            batch = paths[start:start + settings.max_sources_per_call]
            calls += 1
            remaining -= len(batch)
            worker = WorkerKnowledge(scope.cwd, cfg.server.knowledge, os.environ["HARNESS_API_KEY"],
                                     selection=scope, state=managed_cache() / "index.json", trust_env=False)
            try:
                result = extract(worker, cfg.server.gateway, cfg.server.model,
                    "Identify durable design rules, invariants, ownership, failure prevention, or procedures "
                    "grounded only in current snippets from changed or explicitly checkpointed files in the finished session. "
                    "Do not infer that a build or test passed or diagnose a test failure without source evidence.",
                    store=True, idle_confirmed=True, cache=managed_cache(), sources=batch)
                stored.extend({"repository": checkout.name, "id": item["id"], "status": item["status"],
                               "duplicate": item.get("duplicate", False)} for item in result["stored"])
            except Exception:
                failures += 1
    return {"model_calls": calls, "stored": stored, "failed": failures, "unprocessed_sources": remaining}


@contextmanager
def session_lock():
    folder = state_dir() / "lifecycle"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    guard = FileLock(str(folder / "session.lock"), timeout=0)
    try:
        guard.acquire()
    except Timeout as exc:
        raise RuntimeError("Another managed lifecycle is active; attach or finish that session first") from exc
    try:
        yield folder
    finally:
        guard.release()


def run(cfg, config_path, selection, *, lan=False, start_services=None):
    """Trusted operator opt-in, one session at a time on this managed worker."""
    with session_lock() as folder:
        return run_locked(cfg, config_path, selection, folder, lan=lan, start_services=start_services)


def run_locked(cfg, config_path, selection, folder, *, lan=False, start_services=None):
    # A config snapshot is selected once; optional component failures cannot
    # broaden grants. The original host config remains unchanged.
    cfg = cfg.model_copy(deep=True)
    settings = cfg.intelligence.lifecycle
    profile = settings.for_root(selection.cwd)
    report = Report(selection, folder)
    exit_code = 1
    repositories = {}
    initial_visual_digest = None
    def repository_ids():
        from .repository import identity
        return {c.name: identity(c.root, managed_cache() / "index.json")["repository_id"] for c in selection.checkouts}

    def audit_callback(audit):
        report.data["gateway_audit"] = audit
        report.save()

    def memory_callback(observation):
        from .outcomes import SessionMemoryObservation
        report.data["session_memory"] = SessionMemoryObservation.model_validate(observation).model_dump()
        report.save()

    def finish(code, *, interrupted=False, failed=False):
        from .lifecycle_config import selected_visual_capture
        visual = selected_visual_capture(settings, selection) if cfg.server.intelligence else None
        if visual and not interrupted and not failed:
            from .visual_capture import final_review
            result = report.stage("visual_review", lambda: final_review(selection.cwd, visual, report.data.get("gateway_audit"),
                            initial_digest=initial_visual_digest))
            if result is None or result.get("verified") is False:
                code = code or 1
        report.finish(code, interrupted=interrupted)
        if failed:
            report.data["state"] = "failed"
            report.save()
        # A report is already durable even when aggregation/publication fails.
        def summarize_session():
            from .outcomes import from_lifecycle
            if not repositories or repository_ids() != repositories:
                raise ValueError("Workspace identities changed during session; no outcome attribution")
            snapshot_hash = None
            if report.data["stages"].get("verification", {}).get("result", {}).get("verified"):
                try:
                    snapshot_hash = snapshot(selection, cache=managed_cache())["snapshot"]
                except (ValueError, OSError):
                    pass  # retain the observed outcome, but do not claim verification
            outcome = from_lifecycle(report.data, repositories, final_snapshot=snapshot_hash)
            report.data["outcome"] = outcome.model_dump(mode="json")
            report.save()
            return {"verification": outcome.verification, "candidate_references": len(outcome.candidates)}
        recorded = report.stage("outcome", summarize_session)
        if settings.publish_outcomes and recorded is not None and not interrupted and not failed:
            from .outcomes import Outcome
            report.stage("publish_outcome", lambda: publish_outcome(cfg, Outcome.model_validate(report.data["outcome"])))
        return code
    try:
        validate_launch(cfg, config_path, selection, require_key=False)
        if start_services is not None:
            start_services()
        repositories = repository_ids()
        if settings.publish_outcomes:
            report.stage("retry_outcomes", lambda: retry_outcomes(cfg, selection, folder))
        if cfg.intelligence.semantic_navigation:
            if report.stage("semantic_navigation", lambda: prepare_navigation(cfg, selection)) is None:
                cfg.intelligence.semantic_navigation = None
        if profile and profile.graph:
            from .graph_build import ensure_graph
            cfg.intelligence.code_graph = report.stage("graph_prepare",
                lambda: ensure_graph(cfg, config_path, selection, profile.graph)) is not None
        if settings.research:
            from .lifecycle_research import refresh
            report.stage("public_research", lambda: refresh(cfg, folder))
        before = None
        before_all = None
        track_all = bool(profile and profile.graph) or any(
            owner and owner.verification for owner in (settings.for_root(c.root) for c in selection.checkouts))
        def fingerprint():
            nonlocal before
            before = source_fingerprints(selection)
            return {"tracked_sources": sum(len(paths) for paths in before.values())}
        report.stage("capture_inputs", fingerprint)
        if track_all:
            def capture_all():
                nonlocal before_all
                before_all = snapshot(selection, cache=managed_cache())
                return {"files": before_all["files"], "snapshot": before_all["snapshot"]}
            report.stage("capture_build_inputs", capture_all)
        from .lifecycle_config import selected_visual_capture
        visual = selected_visual_capture(settings, selection) if cfg.server.intelligence else None
        if visual:
            from .visual_capture import input_digest
            try:
                initial_visual_digest = input_digest(selection.cwd, visual)
            except (OSError, ValueError):
                # Newly created files may not yet exist. Require a later
                # actual review instead of assuming unchanged inputs.
                initial_visual_digest = None
        # Existing launch invokes the startup refresh (including LAN preflight).
        lifecycle_event("agent", "started")
        report.data["stages"]["agent"] = {"status": "running", "started_at": now()}
        report.save()
        exit_code = launch(cfg, config_path, selection, lan=lan,
                           checkpoint_id=report.id if (settings.learn_on_exit or (settings.research and (settings.research.topics or settings.research.live))) else None,
                           audit_callback=audit_callback, memory_callback=memory_callback)
        report.data["stages"]["agent"].update(status="ok" if exit_code == 0 else "exited",
                                               exit_code=exit_code, completed_at=now())
        report.save()
        lifecycle_event("agent", "completed" if exit_code == 0 else "failed")
        changes = None
        def detect():
            nonlocal changes
            if before is None:
                raise ValueError("No complete initial fingerprint")
            changes = changed_sources(before, source_fingerprints(selection))
            return change_counts(changes)
        report.stage("detect_changes", detect)
        changed = changes is None or any(x["changed"] or x["removed"] for x in changes.values())
        build_inputs_changed = False
        if track_all:
            def detect_all():
                return {"changed": before_all is None or snapshot(selection, cache=managed_cache()) != before_all}
            check = report.stage("detect_build_inputs", detect_all)
            build_inputs_changed = check is None or check["changed"]

        hints = {}
        if settings.learn_on_exit:
            from .task_checkpoint import queue_path, validated_hints
            path = queue_path(managed_cache(), report.id)
            def consume():
                nonlocal hints
                try:
                    hints = validated_hints(selection, path)
                    return {name: len(paths) for name, paths in hints.items()}
                finally:
                    path.unlink(missing_ok=True)
                    Path(str(path) + ".lock").unlink(missing_ok=True)
            report.stage("task_checkpoints", consume)
        if settings.research and settings.research.topics:
            from .task_checkpoint import topic_path, load_topics
            from .lifecycle_research import refresh as refresh_research
            topics = topic_path(managed_cache(), report.id)
            def process_topics():
                try:
                    requested = load_topics(topics, {t.id for t in settings.research.topics})
                    return refresh_research(cfg, folder, requested_topics=requested)
                finally:
                    topics.unlink(missing_ok=True)
                    Path(str(topics) + ".lock").unlink(missing_ok=True)
            report.stage("requested_public_research", process_topics)
        if not changed and not hints and not build_inputs_changed:
            for name in ("verification", "final_index", "graph_refresh", "learning"):
                report.skip(name, "No eligible tracked source changes or task checkpoints")
            return finish(exit_code)

        # The primary profile is the integration gate; also verify changed
        # writable siblings using their own explicitly enrolled owner profiles.
        plans = []
        for checkout in selection.checkouts:
            owner = settings.for_root(checkout.root)
            touched = build_inputs_changed or changes is None or any(changes.get(checkout.name, {}).values()) or bool(hints.get(checkout.name))
            if checkout.access == "write" and owner and owner.verification and (checkout.name == selection.primary or touched):
                plans.append((Selection(checkout.name, selection.checkouts, selection.plain), owner.verification))
        validation = None
        if plans:
            from .verification import verify
            def check():
                nonlocal validation
                reports = []
                for scope, spec in plans:
                    try:
                        item = verify(cfg, config_path, scope, spec)
                        reports.append({"repository": scope.primary, "verified": item["verified"],
                            "report_file": item["report_file"], "junit": item["execution"]["junit"],
                            "inputs_unchanged": item["inputs_unchanged"],
                            "snapshot": item.get("input_after", {}).get("snapshot"),
                            "spec_sha256": item.get("spec_sha256")})
                    except Exception as exc:
                        reports.append({"repository": scope.primary, "verified": False,
                            "inputs_unchanged": False, "error": type(exc).__name__})
                validation = {"verified": all(x["verified"] for x in reports),
                              "inputs_unchanged": all(x["inputs_unchanged"] for x in reports),
                              "reports": reports}
                return validation
            verified = report.stage("verification", check)
            if verified is None or not verified["verified"]:
                exit_code = exit_code or 1
        else:
            report.skip("verification", "No host-owned verification spec for selected or changed checkouts")

        def refresh():
            result = launch(cfg, config_path, selection, refresh_only=True)
            if result:
                raise RuntimeError("Final index refresh failed")
            return {"synced": True}
        synced = report.stage("final_index", refresh)
        if synced is None:
            exit_code = exit_code or 1
        if profile and profile.graph:
            from .graph_build import ensure_graph
            report.stage("graph_refresh", lambda: ensure_graph(cfg, config_path, selection, profile.graph))
        else:
            report.skip("graph_refresh", "No pinned graph producer for selected primary")
        if not settings.learn_on_exit:
            report.skip("learning", "Disabled by operator")
        elif synced is None or changes is None:
            report.skip("learning", "Current scoped evidence unavailable")
        elif plans and (validation is None or not validation["inputs_unchanged"]):
            report.skip("learning", "Verification did not establish unchanged inputs")
        else:
            learning_sources = {name: {"changed": list(dict.fromkeys(value["changed"] + hints.get(name, []))),
                                       "removed": value["removed"]} for name, value in changes.items()}
            for name, paths in hints.items():
                learning_sources.setdefault(name, {"changed": paths, "removed": 0})
            report.stage("learning", lambda: learn_changed(cfg, selection, learning_sources))
        return finish(exit_code)
    except KeyboardInterrupt:
        for stage in report.data["stages"].values():
            if stage["status"] == "running":
                stage.update(status="interrupted", completed_at=now())
        finish(130, interrupted=True)
        return 130
    except Exception as exc:
        for stage in report.data["stages"].values():
            if stage["status"] == "running":
                stage.update(status="failed", error=type(exc).__name__, completed_at=now())
        report.data["error"] = type(exc).__name__
        finish(1, failed=True)
        raise
