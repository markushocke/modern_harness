"""Read-only retrieval evaluation against operator-authored gold source locations."""
import json
from pathlib import Path, PurePosixPath
from time import perf_counter

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, field_validator


class Location(BaseModel):
    model_config = ConfigDict(extra="forbid")
    repository: str
    relative_path: str
    line: int | None = Field(default=None, ge=1)

    @field_validator("relative_path")
    @classmethod
    def relative(cls, value):
        path = PurePosixPath(value)
        if path.is_absolute() or ".." in path.parts or not path.parts:
            raise ValueError("Expected a repository-relative source path")
        return value


class Case(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str = Field(min_length=1, max_length=8000)
    expected: list[Location] = Field(min_length=1, max_length=30)


def load_cases(path):
    path = Path(path)
    if path.stat().st_size > 256_000:
        raise ValueError("Benchmark case file exceeds 256 KB")
    cases = TypeAdapter(list[Case]).validate_json(path.read_bytes())
    if not 1 <= len(cases) <= 50:
        raise ValueError("Use 1..50 fixed cases")
    return cases


def score(result, gold):
    hits = result["items"]
    locations = {(x["repository"], x.get("relative_path"), x.get("line")) for x in hits}
    found = sum(any(repo == x.repository and path == x.relative_path and
                    (x.line is None or line == x.line) for repo, path, line in locations)
                for x in gold)
    return {"found": found, "expected": len(gold), "recall": found / len(gold),
            "returned_fragments": len(hits), "context_chars": len(json.dumps(result, ensure_ascii=False))}


def evaluate(worker, cases, max_chars=12000):
    from .worker_mcp import route_context
    if not 2000 <= max_chars <= 32000:
        raise ValueError("max_chars must be 2000..32000")
    primary = worker.selected().primary
    for case in cases:
        for location in case.expected:
            worker.selected().get(location.repository)
    report = []
    for case in cases:
        start = perf_counter()
        scope = worker.scope(primary)
        hits = worker.read("POST", "/knowledge/search", json={"query": case.query, "limit": 12,
                           "repository_id": scope})
        baseline = route_context([{"repository": primary, "repository_id": scope, "results": hits}],
                                 primary, max_chars, ranks=12)
        a = {**score(baseline, case.expected), "latency_seconds": perf_counter() - start}
        start = perf_counter()
        context = worker.task_context(case.query, max_chars)
        b = {**score(context, case.expected), "latency_seconds": perf_counter() - start}
        report.append({"query": case.query, "primary_hybrid": a, "workspace_context": b})
    summary = {}
    for method in ("primary_hybrid", "workspace_context"):
        found = sum(x[method]["found"] for x in report)
        expected = sum(x[method]["expected"] for x in report)
        summary[method] = {"recall": found / expected,
                           "mean_context_chars": sum(x[method]["context_chars"] for x in report) / len(report),
                           "mean_latency_seconds": sum(x[method]["latency_seconds"] for x in report) / len(report)}
    return {"scope": primary, "max_chars": max_chars,
            "note": "The baseline uses only the primary checkout; this measures retrieval, not model/task success.",
            "summary": summary, "cases": report}
