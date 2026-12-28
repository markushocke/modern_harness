"""Paired public-task benchmark with human scoring, not a model-as-truth oracle."""
import hashlib
import json
from pathlib import Path
from time import perf_counter

import httpx
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from .credentials import load_key
from .gateway_session import model_session
from .lifecycle_config import selected_live_policy
from .outcomes import GatewayAudit
from .verification import save_report
from .worker_services import state_dir


class Case(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")
    query: str = Field(min_length=1, max_length=4000)
    rubric: list[str] = Field(min_length=1, max_length=12)


def load_cases(path):
    path = Path(path)
    if path.stat().st_size > 128_000:
        raise ValueError("Research benchmark cases exceed 128 KB")
    cases = TypeAdapter(list[Case]).validate_json(path.read_bytes())
    if (not 1 <= len(cases) <= 8 or len({c.id for c in cases}) != len(cases)
            or any(not c.query.strip() or any(not r.strip() or len(r) > 400 for r in c.rubric) for c in cases)):
        raise ValueError("Use 1..8 unique public cases with 1..12 explicit rubric criteria")
    return cases


def compare(cfg, selection, cache, cases, *, repetitions=1, max_tokens=2048, idle_confirmed=False,
            public_confirmed=False, transport=None, clock=perf_counter, folder=None):
    if not idle_confirmed or not public_confirmed:
        raise ValueError("Research benchmark requires --idle-confirmed and --live-research for public tasks")
    live = selected_live_policy(cfg.intelligence.lifecycle, selection)
    if not cfg.server.intelligence or not live or not live.deep or cfg.server.model not in live.deep.model_aliases:
        raise ValueError("Enable deep research on a qualified local model for this workspace")
    if (not 1 <= len(cases) <= 8 or not 1 <= repetitions <= 3
            or not 1024 <= max_tokens <= min(cfg.agent.output, 8192)):
        raise ValueError("Use 1..8 cases, 1..3 repetitions and 1024..8192 output tokens within the model limit")
    load_key("HARNESS_API_KEY")
    rows = []
    endpoint = cfg.server.gateway.removesuffix("/v1") + "/internal/intelligence/session"
    # Both variants are scoped with the same model, query, HIGH request and
    # output budget. Fresh session per attempt; no retained sources/lessons.
    with httpx.Client(timeout=max(300, live.timeout_seconds + 300), trust_env=False,
                      follow_redirects=False, transport=transport) as http:
        for index, case in enumerate(cases):
            for repetition in range(repetitions):
                order = (False, True) if (index + repetition) % 2 == 0 else (True, False)
                for deep in order:
                    row = {"case": case.id, "repetition": repetition + 1,
                           "variant": "deep" if deep else "scoped_baseline", "status": "error",
                           "human_scores": [None] * len(case.rubric)}
                    start = clock()
                    try:
                        with model_session(cfg, selection, cache, transport=transport, live_probe=deep) as token:
                            headers = {"Authorization": "Bearer " + token}
                            response = http.post(cfg.server.gateway + "/chat/completions", headers=headers,
                                json={"model": cfg.server.model, "messages": [{"role": "user", "content": case.query}],
                                      "reasoning_effort": "high", "stream": False, "max_tokens": max_tokens})
                            response.raise_for_status()
                            data = response.json()
                            choice = data["choices"][0]
                            answer = choice["message"]["content"]
                            if not isinstance(answer, str) or len(answer.encode()) > 256_000:
                                raise ValueError("Invalid benchmark answer")
                            audit_response = http.get(endpoint + "/audit", headers=headers)
                            audit_response.raise_for_status()
                            audit = GatewayAudit.model_validate(audit_response.json())
                            counts = audit.live_research
                            if not deep and counts:
                                raise ValueError("Baseline unexpectedly used live research")
                            row.update(status="complete" if choice["finish_reason"] == "stop" else "incomplete",
                                       answer=answer, context=response.headers.get("X-Harness-Context"),
                                       finish_reason=choice["finish_reason"], research=counts,
                                       reports=[r.model_dump(mode="json") for r in audit.deep_reports])
                            if deep and not counts.get("deep_model_calls"):
                                row["status"] = "research_not_observed"
                            usage = data.get("usage")
                            if isinstance(usage, dict):
                                for name in ("prompt_tokens", "completion_tokens"):
                                    if type(usage.get(name)) is int and usage[name] >= 0:
                                        row[name] = usage[name]
                    except (httpx.HTTPError, ValueError, RuntimeError, KeyError, TypeError, IndexError):
                        pass
                    row["elapsed_seconds"] = round(clock() - start, 3)
                    rows.append(row)
    summary = {}
    for variant in ("scoped_baseline", "deep"):
        subset = [r for r in rows if r["variant"] == variant]
        summary[variant] = {"attempts": len(subset), "complete": sum(r["status"] == "complete" for r in subset),
                            "mean_seconds": sum(r["elapsed_seconds"] for r in subset) / len(subset),
                            "deep_reviewed": sum(r.get("research", {}).get("deep_reviewed", 0) for r in subset)}
    report = {"model": cfg.server.model, "requested_reasoning": "high", "max_tokens": max_tokens,
              "cases_sha256": hashlib.sha256(json.dumps([c.model_dump() for c in cases], sort_keys=True).encode()).hexdigest(),
              "rubrics": {c.id: c.rubric for c in cases}, "samples": rows, "summary": summary,
              "score_scale": {"0": "absent or wrong", "1": "partial", "2": "well supported", "null": "not scored"},
              "limitations": "Human verification required. HIGH request is not proof of backend compliance. "
                             "Live sources and cache state may vary. Text-answer benchmark, not a rendered or built artifact test."}
    path = save_report(report, Path(folder or state_dir() / "benchmarks"))
    # Answer text is persisted only in the local mode-0600 benchmark file.
    return {"report_file": path, "model": cfg.server.model, "summary": summary, "quality": "human_review_required"}
