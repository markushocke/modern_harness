"""Owner-side adapters for existing host-observed checks, never self-grading."""
from hashlib import sha256
import json
from uuid import uuid4

import httpx

from .goal_workflow import Change, HostEvidence
from .project_events import host_event


def owner_request(cfg, project, *, change=None, history=False):
    from .project_cli import admin_client
    data={"scope":project.scope.model_dump(mode="json")}
    if change is not None:
        data["change"]=change.model_dump(mode="json",exclude_none=True)
    if history:
        data["history"]=True
    with admin_client(cfg) as admin:
        r=admin.post("/internal/projects/goal-owner",json=data,timeout=15)
        r.raise_for_status()
        return r.json()


def digest(value):
    return sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(",",":")).encode()).hexdigest()


def lifecycle_evidence(report):
    """Extract from the fresh host lifecycle receipt, not sandbox assertions."""
    if report.get("state") not in ("completed","failed") or not report.get("id"):
        return []
    results=[]
    for name,kind in (("verification","functional"),("visual_review","visual")):
        stage=report.get("stages",{}).get(name,{})
        if stage.get("status") in (None,"skipped","running"):
            continue
        result=stage.get("result") or {}
        if kind=="functional":
            # Reuse the existing final outcome gate: a passing stage may
            # have become stale after subsequent file changes.
            final=report.get("outcome") or {}
            receipts=final.get("test_evidence") or []
            snapshots={r.get("snapshot") for r in receipts}
            passed=(result.get("verified") is True and result.get("inputs_unchanged") is True
                    and final.get("verification")=="passed" and bool(receipts) and len(snapshots)==1
                    and None not in snapshots)
            snapshot=next(iter(snapshots)) if passed else None
            observation="Configured offline build/test receipt; passing requires the existing final unchanged-snapshot gate."
        else:
            passed=result.get("verified") is True and result.get("status")=="model_reviewed" and result.get("enrolled_inputs_unchanged") is True
            snapshot=(report.get("gateway_audit",{}).get("artifact_review") or {}).get("input_digest")
            observation="Local model review of enrolled visual inputs; not proof of motion, physics or functional correctness."
        outcome="passed" if passed else "failed" if kind=="functional" and result.get("verified") is False else "incomplete"
        results.append(HostEvidence(kind=kind,receipt=digest({"id":report["id"],"stage":name,"result":result,"snapshot":snapshot,"outcome":outcome}),
                                    snapshot=snapshot,outcome=outcome,observation=observation))
    return results


def record_evidence(cfg, project, receipt, store, session_id=None):
    """No automatic criterion acceptance. The exact owner receipt remains inspectable."""
    identifier=session_id or uuid4()
    if not project.capabilities.goal_workflow:
        return False
    try:
        state=owner_request(cfg,project)["goal"]
        if not state:
            return False
        owner_request(cfg,project,change=Change(revision=state["revision"],action="evidence",evidence=receipt))
        store.add(host_event(identifier,"goal_evidence","completed",component="goal"))
        return True
    except (httpx.HTTPError,ValueError,TypeError,KeyError,OSError):
        store.add(host_event(identifier,"goal_evidence","incomplete",component="goal"))
        return False
