"""Paired coding-task benchmark, actual offline build/JUnit on disposable inputs.
Trusted fixture and verification spec are operator selected. No generated shell
commands, no writes to the approved checkout and no automatic learning.
"""
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import subprocess
import tempfile
from time import perf_counter

import httpx
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator

from .verification import VerificationSpec, save_report, verify
from .gateway_session import model_session
from .credentials import load_key
from .workspaces import Checkout, Selection
from .code_graph import snapshot

MAX_BYTES = 5 * 1024 * 1024


def relative(value):
    p = PurePosixPath(value)
    if p.is_absolute() or not p.parts or any(x in (".", "..", ".git") for x in p.parts) or "\\" in value:
        raise ValueError("Invalid fixture-relative path")
    return p


class CodingCase(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")
    query: str = Field(min_length=1, max_length=4000)
    fixture: str = Field(min_length=1, max_length=1024)
    files: list[str] = Field(min_length=2, max_length=100)
    target: str = Field(min_length=1, max_length=1024)
    verification: VerificationSpec

    @model_validator(mode="after")
    def validate_paths(self):
        names = [str(relative(p)) for p in self.files]
        if names != self.files or len(set(names)) != len(names) or self.target not in names:
            raise ValueError("Require unique canonical files including the target")
        relative(self.fixture)
        return self


def load_cases(path):
    path = Path(path).resolve()
    if path.stat().st_size > 256_000:
        raise ValueError("Coding benchmark manifest too large")
    cases = TypeAdapter(list[CodingCase]).validate_json(path.read_bytes())
    if not 1 <= len(cases) <= 10 or len({c.id for c in cases}) != len(cases):
        raise ValueError("Use 1..10 distinct coding cases")
    return cases, path.parent


def freeze(case, directory):
    root = directory / relative(case.fixture)
    if root.resolve() != root or not root.is_dir():
        raise ValueError("Fixture must be a real canonical directory")
    result, total = {}, 0
    for name in case.files:
        path = root / relative(name)
        if path.resolve() != path or not path.is_file() or path.stat().st_size > MAX_BYTES:
            raise ValueError("Fixture files must be bounded regular files without symlinks")
        data = path.read_bytes()
        total += len(data)
        if total > MAX_BYTES:
            raise ValueError("Fixture exceeds byte budget")
        result[name] = data
    text = result[case.target].decode("utf-8")
    if len(text) > 16000:
        raise ValueError("Target too large for controlled benchmark")
    digest = hashlib.sha256(json.dumps({n: hashlib.sha256(b).hexdigest() for n, b in result.items()},
                                          sort_keys=True).encode()).hexdigest()
    return result, text, digest


def test_output(cfg, config_path, case, files, content, *, run_verify=verify):
    # A new disposable repository per sample; no fixture executable is run on
    # the host. A pinned operator test/build spec is run only via offline nono.
    # Do not expose the real checkout to the verification sandbox.
    from .worker_services import state_dir
    folder = state_dir().parent / "benchmark-fixtures"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="sample-", dir=folder) as temp:
        root = Path(temp).resolve()
        for name, data in files.items():
            dest = root / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(content.encode() if name == case.target else data)
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "GIT_CONFIG_NOSYSTEM": "1",
               "GIT_CONFIG_GLOBAL": "/dev/null", "HOME": str(root)}
        subprocess.run(["git", "init", "-q", str(root)], env=env, check=True, timeout=10)
        subprocess.run(["git", "-C", str(root), "add", "-f", "--", *files], env=env, check=True, timeout=10)
        selection = Selection("sample", (Checkout("sample", root, "write"),))
        report = run_verify(cfg, config_path, selection, case.verification)
        junit = report["execution"].get("junit") or {}
        return {"verified": report["verified"], "tests": junit.get("tests", 0),
                "verification_report": report.get("report_file")}


def compare(cfg, config_path, selection, cache, cases, directory, *, repetitions=2, max_tokens=1024,
            idle_confirmed=False, transport=None, run_verify=verify, clock=perf_counter, folder=None):
    if not idle_confirmed or not cfg.server.intelligence:
        raise ValueError("Require idle-confirmed local model and scoped gateway")
    if not 1 <= repetitions <= 5 or not 1 <= max_tokens <= min(cfg.agent.output, 8192):
        raise ValueError("Invalid repetitions or output budget")
    if not 1 <= len(cases) <= 10 or len({c.id for c in cases}) != len(cases):
        raise ValueError("Use 1..10 distinct coding cases")
    load_key("HARNESS_API_KEY")
    before = snapshot(selection, cache=cache)
    frozen = [freeze(case, directory) for case in cases]
    rows = []
    with model_session(cfg, selection, cache, transport=transport) as scoped:
        with httpx.Client(timeout=300, trust_env=False, follow_redirects=False, transport=transport) as http:
            for index, (case, (files, original, digest)) in enumerate(zip(cases, frozen, strict=True)):
                task = {"task": case.query, "target": case.target, "current_content": original}
                messages = [{"role": "system", "content": 'Replace only the target file. Return one JSON object {"content":"complete replacement text"}, no markdown.'},
                            {"role": "user", "content": json.dumps(task, ensure_ascii=False)}]
                for rep in range(repetitions):
                    order = ("baseline", "harness") if (index + rep) % 2 == 0 else ("harness", "baseline")
                    for variant in order:
                        started = clock()
                        result = {"case": case.id, "fixture_sha256": digest, "variant": variant,
                                  "repetition": rep + 1, "verified": False, "status": "error"}
                        try:
                            token = scoped if variant == "harness" else os.environ["HARNESS_API_KEY"]
                            r = http.post(cfg.server.gateway + "/chat/completions", headers={"Authorization": "Bearer " + token},
                                json={"model": cfg.server.model, "messages": messages, "stream": False,
                                      "temperature": 0, "max_tokens": max_tokens})
                            r.raise_for_status()
                            context = r.headers.get("X-Harness-Context")
                            if context not in ("unscoped", "enriched", "no_context", "retrieval_error", "budget", "unsupported") or (
                                (variant == "baseline") != (context == "unscoped")):
                                raise ValueError("Wrong gateway benchmark path")
                            result["context"] = context
                            choice = r.json()["choices"][0]
                            if choice["finish_reason"] != "stop":
                                raise ValueError("Incomplete replacement")
                            answer = json.loads(choice["message"]["content"])
                            if (not isinstance(answer, dict) or set(answer) != {"content"}
                                    or not isinstance(answer["content"], str) or not 0 < len(answer["content"]) <= 64000):
                                raise ValueError("Invalid replacement")
                            result["generation_seconds"] = clock() - started
                            result.update(test_output(cfg, config_path, case, files, answer["content"], run_verify=run_verify))
                            result["status"] = "passed" if result["verified"] else "failed"
                        except (ValueError, KeyError, TypeError, IndexError, OSError, httpx.HTTPError, RuntimeError, subprocess.SubprocessError):
                            pass
                        result["elapsed_seconds"] = clock() - started
                        rows.append(result)
    summary = {}
    for variant in ("baseline", "harness"):
        values = [r for r in rows if r["variant"] == variant]
        summary[variant] = {"attempts": len(values), "verified": sum(r["verified"] for r in values),
                            "mean_seconds": sum(r["elapsed_seconds"] for r in values) / len(values)}
    from .worker_services import state_dir
    report = {"model": cfg.server.model, "inputs_unchanged": before == snapshot(selection, cache=cache),
              "summary": summary, "samples": rows, "repetitions": repetitions,
              "limitations": "Single-file controlled coding cases, actual offline tests; no agent tool loop or automatic lesson approval."}
    report["report_file"] = save_report(report, Path(folder or state_dir() / "benchmarks"))
    return report
