"""Controlled paired real model calls: the same configured model, with/without context."""
import hashlib
import json
import os
from pathlib import Path
from time import perf_counter

import httpx
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from .credentials import load_key
from .gateway_session import model_session
from .worker_services import state_dir
from .verification import save_report


class Case(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")
    query: str = Field(min_length=1, max_length=4000)
    # Exact expected answer; operator writes the rubric. No model-as-judge.
    expected: str = Field(min_length=1, max_length=4000)


def load_cases(path):
    path = Path(path)
    if path.stat().st_size > 256_000:
        raise ValueError("Model benchmark cases exceed 256 KB")
    cases = TypeAdapter(list[Case]).validate_json(path.read_bytes())
    if not 1 <= len(cases) <= 20 or len({c.id for c in cases}) != len(cases):
        raise ValueError("Use 1..20 cases with distinct IDs")
    if any(not c.expected.strip() or not c.query.strip() for c in cases):
        raise ValueError("Empty rubric or query")
    return cases


def compare(cfg, selection, cache, cases, *, repetitions=2, max_tokens=256,
            idle_confirmed=False, transport=None, clock=perf_counter, folder=None):
    if not 1 <= len(cases) <= 20 or len({c.id for c in cases}) != len(cases):
        raise ValueError("Use 1..20 cases with distinct IDs")
    if not idle_confirmed:
        raise ValueError("Confirm the local model is idle with --idle-confirmed")
    if not cfg.server.intelligence:
        raise ValueError("Scoped gateway is disabled")
    if not 1 <= repetitions <= 5 or not 1 <= max_tokens <= min(cfg.agent.output, 2048):
        raise ValueError("Repetitions must be 1..5 and output within the configured limit (max 2048)")
    load_key("HARNESS_API_KEY")
    from .code_graph import snapshot
    before = snapshot(selection, cache=cache)
    rows = []
    # One independent scope for the scoped variant; no tools, no edits, no
    # learning/checkpoint/public egress. Alternate order to reduce warm-cache bias.
    with model_session(cfg, selection, cache, transport=transport) as scoped:
        with httpx.Client(timeout=300, trust_env=False, follow_redirects=False, transport=transport) as http:
            for index, case in enumerate(cases):
                for repetition in range(repetitions):
                    order = ("baseline", "harness") if (index + repetition) % 2 == 0 else ("harness", "baseline")
                    for variant in order:
                        token = scoped if variant == "harness" else os.environ["HARNESS_API_KEY"]
                        start = clock()
                        result = {"case": case.id, "repetition": repetition + 1, "variant": variant,
                                  "correct": False, "status": "error"}
                        try:
                            r = http.post(cfg.server.gateway + "/chat/completions",
                                headers={"Authorization": "Bearer " + token},
                                json={"model": cfg.server.model, "messages": [{"role": "user", "content": case.query}],
                                      "temperature": 0, "max_tokens": max_tokens, "stream": False})
                            r.raise_for_status()
                            body = r.json()
                            choice = body["choices"][0]
                            answer = choice["message"]["content"]
                            context = r.headers.get("X-Harness-Context")
                            if context not in ("unscoped", "enriched", "no_context", "retrieval_error", "budget", "unsupported"):
                                raise ValueError("Unexpected gateway context outcome")
                            if (variant == "baseline" and context != "unscoped") or (variant == "harness" and context == "unscoped"):
                                raise ValueError("Benchmark variant did not traverse intended gateway path")
                            result.update(status="complete" if choice["finish_reason"] == "stop" and isinstance(answer, str) else "incomplete",
                                          context=context, context_items=int(r.headers.get("X-Harness-Context-Items", "0")))
                            result["correct"] = result["status"] == "complete" and answer.strip() == case.expected.strip()
                            usage = body.get("usage") or {}
                            for name in ("prompt_tokens", "completion_tokens"):
                                if type(usage.get(name)) is int and usage[name] >= 0:
                                    result[name] = usage[name]
                        except (httpx.HTTPError, ValueError, KeyError, TypeError, IndexError):
                            pass
                        result["elapsed_seconds"] = clock() - start
                        rows.append(result)
    summary = {}
    for variant in ("baseline", "harness"):
        values = [r for r in rows if r["variant"] == variant]
        summary[variant] = {"attempts": len(values), "correct": sum(r["correct"] for r in values),
                            "complete": sum(r["status"] == "complete" for r in values),
                            "mean_seconds": sum(r["elapsed_seconds"] for r in values) / len(values),
                            "accuracy": sum(r["correct"] for r in values) / len(values),
                            "enriched": sum(r.get("context") == "enriched" for r in values)}
    after = snapshot(selection, cache=cache)
    report = {"model": cfg.server.model, "snapshot": before["snapshot"], "inputs_unchanged": before == after, "cases_sha256": hashlib.sha256(
                json.dumps([c.model_dump() for c in cases], sort_keys=True).encode()).hexdigest(),
              "repetitions": repetitions, "max_tokens": max_tokens, "summary": summary, "samples": rows,
              "limitations": "Exact answer comparison; not coding-task/build success. Errors count as incorrect. Discard comparisons if inputs changed. No prompts or answers retained."}
    report["report_file"] = save_report(report, Path(folder or state_dir() / "benchmarks"))
    return report
