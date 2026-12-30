"""Paired public-task benchmark with human scoring, not a model-as-truth oracle."""
import hashlib
import json
from pathlib import Path
from time import perf_counter

import httpx
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from .credentials import load_key
from .gateway_session import model_session
from .gateway_timeouts import live_response_timeout_seconds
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
    with httpx.Client(timeout=live_response_timeout_seconds(live.timeout_seconds), trust_env=False,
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
                                details = usage.get("completion_tokens_details")
                                reasoning = details.get("reasoning_tokens") if isinstance(details, dict) else None
                                if type(reasoning) is int and 0 <= reasoning <= max_tokens:
                                    row["reasoning_tokens"] = reasoning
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
    for variant, stats in summary.items():
        subset = [r for r in rows if r["variant"] == variant]
        for name in ("prompt_tokens", "completion_tokens", "reasoning_tokens"):
            reported = [r[name] for r in subset if name in r]
            if reported:
                stats[name + "_reported_sum"] = sum(reported)
                stats[name + "_reported_samples"] = len(reported)
        for name in ("deep_prompt_tokens", "deep_completion_tokens", "deep_reasoning_tokens", "deep_model_calls"):
            reported = [r["research"][name] for r in subset if name in r.get("research", {})]
            if reported:
                stats[name + "_reported_sum"] = sum(reported)
                stats[name + "_reported_samples"] = len(reported)
    report = {"model": cfg.server.model, "requested_reasoning": "high", "max_tokens": max_tokens,
              "cases_sha256": hashlib.sha256(json.dumps([c.model_dump() for c in cases], sort_keys=True).encode()).hexdigest(),
              "rubrics": {c.id: c.rubric for c in cases}, "samples": rows, "summary": summary,
              "score_scale": {"0": "absent or wrong", "1": "partial", "2": "well supported", "null": "not scored"},
              "limitations": "Human verification required. HIGH request is not proof of backend compliance. "
                             "Live sources and cache state may vary. Text-answer benchmark, not a rendered or built artifact test."}
    path = save_report(report, Path(folder or state_dir() / "benchmarks"))
    # Answer text is persisted only in the local mode-0600 benchmark file.
    return {"report_file": path, "model": cfg.server.model, "summary": summary, "quality": "human_review_required"}


def score_report(path):
    """Summarize explicit human rubric scores; no optimistic missing-pair filtering."""
    source = Path(path)
    if source.stat().st_size > 16 * 1024 * 1024:
        raise ValueError("Benchmark report exceeds byte budget")
    data = json.loads(source.read_text())
    rubrics, samples = data["rubrics"], data["samples"]
    if not isinstance(rubrics, dict) or not 1 <= len(rubrics) <= 8 or not isinstance(samples, list) or not 2 <= len(samples) <= 48:
        raise ValueError("Invalid benchmark report")
    pairs = {}
    for row in samples:
        case, rep, variant = row["case"], row["repetition"], row["variant"]
        scores = row["human_scores"]
        if (case not in rubrics or type(rep) is not int or not 1 <= rep <= 3
                or variant not in ("scoped_baseline", "deep")
                or not isinstance(rubrics[case], list) or not 1 <= len(rubrics[case]) <= 12
                or not isinstance(scores, list) or len(scores) != len(rubrics[case])
                or any(x is not None and (type(x) is not int or not 0 <= x <= 2) for x in scores)):
            raise ValueError("Invalid human score row")
        pair = pairs.setdefault((case, rep), {})
        if variant in pair:
            raise ValueError("Duplicate benchmark variant")
        if row.get("status") != "complete" or None in scores:
            pair[variant] = None
        else:
            pair[variant] = sum(scores) / (2 * len(scores))
    repetitions = max(rep for _, rep in pairs)
    if set(pairs) != {(case, rep) for case in rubrics for rep in range(1, repetitions+1)}:
        raise ValueError("Benchmark report omits task/repetition pairs")
    if any(set(p) != {"scoped_baseline", "deep"} for p in pairs.values()):
        raise ValueError("Benchmark report lacks paired variant")
    complete = [p for p in pairs.values() if all(v is not None for v in p.values())]
    # Do not publish a positive aggregate if incomplete/failed cases were omitted.
    return {"pairs": len(pairs), "scored_pairs": len(complete),
            "complete": len(complete) == len(pairs),
            "baseline_mean": sum(p["scoped_baseline"] for p in complete)/len(pairs) if len(complete) == len(pairs) else None,
            "deep_mean": sum(p["deep"] for p in complete)/len(pairs) if len(complete) == len(pairs) else None,
            "paired_delta": sum(p["deep"]-p["scoped_baseline"] for p in complete)/len(pairs) if len(complete) == len(pairs) else None,
            "limitations": "Operator-entered quality scores, not an automated factual or visual proof."}
