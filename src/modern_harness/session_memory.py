"""Optional local Funes adapter. No upstream installer/plugin/hook is executed
on behalf of an agent. The only persisted inputs are opted-in text turns from
the managed, isolated OpenCode V2 session store. All Funes tool invocations
are explicit argv inside nono; remote memory and publishing are absent.
"""
from datetime import datetime, timezone
from io import BytesIO
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import time
from typing import Literal
from contextlib import closing, contextmanager

from filelock import FileLock
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

NAME = "session_memory"
MAX_OUTPUT = 48_000
MAX_TURNS = 2000
MAX_SESSIONS = 100
MAX_TEXT = 4000
SECRET = re.compile(r"(?i)(?:api[_ -]?key|password|passwd|secret|access[_ -]?token|authorization|credential)\s*[:=]|"
                    r"\bbearer\s+\S+|-----BEGIN [A-Z ]*PRIVATE KEY-----|\b(?:sk-[a-z0-9_-]{12,}|"
                    r"gh[pousr]_[a-z0-9]{12,}|mh-session-[a-z0-9_-]{12,}|hf_[a-z0-9]{12,})\b")


class SessionMemorySpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    allow_local_transcripts: Literal[True]
    executable: str
    executable_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    version: str = Field(pattern=r"^[0-9]+\.[0-9]+\.[0-9]+$")
    model_cache: str


class RecallCase(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")
    query: str = Field(min_length=1, max_length=1000)
    expected_session: str = Field(pattern=r"^[a-f0-9]{64}$")
    expected_text: str = Field(min_length=1, max_length=500)


class SessionMemoryConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    spec: SessionMemorySpec
    root: str
    workspace: str
    benchmark_cases: list[RecallCase] = Field(default_factory=list, max_length=20)


def scope_root(selection):
    from .project_runtime import state_dir
    key = hashlib.sha256(selection.encode().encode()).hexdigest()
    return state_dir() / "session-memory" / key


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def validate(spec, selection, cache):
    from .project_runtime import state_dir
    exe, models = Path(spec.executable).expanduser(), Path(spec.model_cache).expanduser()
    for path in (exe, models):
        if not path.is_absolute() or path.resolve(strict=True) != path:
            raise ValueError("Funes tool and model cache must be explicit canonical paths")
        for other in (cache, state_dir(), *(c.root for c in selection.checkouts)):
            if path.is_relative_to(other) or other.is_relative_to(path):
                raise ValueError("Funes installation/cache overlaps writable or private state")
    if not exe.is_file() or not os.access(exe, os.X_OK) or digest(exe) != spec.executable_sha256:
        raise ValueError("Funes executable missing or digest mismatch")
    if not models.is_dir() or (models / "token").exists():
        raise ValueError("Use a dedicated prewarmed model-only Hugging Face cache without credentials")
    root = scope_root(selection)
    if root.resolve() != root.absolute():
        raise ValueError("Session memory state cannot be a symbolic link")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    for child in ("opencode-data", "funes", "turns", "home"):
        path = root / child
        if path.is_symlink() or (path.exists() and not path.is_dir()):
            raise ValueError("Unsafe session memory state")
        path.mkdir(mode=0o700, exist_ok=True)
    return exe, models, root


@contextmanager
def scope_canary(root):
    """Probe a real sibling private file, never another project's actual history."""
    if root is None:
        yield None
        return
    import tempfile
    with tempfile.TemporaryDirectory(prefix="scope-probe-", dir=Path(root).parent) as temp:
        path = Path(temp) / "private"
        path.write_text("isolation probe")
        path.chmod(0o600)
        yield str(path)


def prepare(spec, selection, cache, directory, *, cases=()):
    _, _, root = validate(spec, selection, cache)
    path = directory / "session-memory.json"
    config = SessionMemoryConfig(spec=spec, root=str(root), workspace=selection.encode(), benchmark_cases=list(cases))
    path.write_text(config.model_dump_json())
    path.chmod(0o600)
    return path, root


def load(path):
    from .workspaces import decode
    from .repository import cache_dir
    data = SessionMemoryConfig.model_validate_json(Path(path).read_bytes())
    selection = decode(data.workspace, Path.cwd())
    _, _, root = validate(data.spec, selection, cache_dir())
    if str(root) != data.root:
        raise ValueError("Session-memory scope changed")
    return data, selection


def environment(data):
    root = Path(data.root)
    # Do not forward gateway keys, tokens, arbitrary HF config or user HOME.
    return {"PATH": "/usr/bin:/bin", "HOME": str(root / "home"), "FUNES_HOME": str(root / "funes"),
            "HF_HUB_CACHE": data.spec.model_cache, "HF_HOME": str(root / "home" / ".hf"),
            "HF_HUB_OFFLINE": "1", "HF_HUB_DISABLE_IMPLICIT_TOKEN": "1",
            "DO_NOT_TRACK": "1", "FUNES_NO_TELEMETRY": "1", "CUDA_VISIBLE_DEVICES": "",
            "NO_COLOR": "1", "COLUMNS": "100"}


def invoke(data, argv, *, timeout=60, limit=MAX_OUTPUT):
    from .verification import execute
    from .tool_telemetry import observe
    with observe("funes","invoke"):
        output = BytesIO()
        result = execute([data.spec.executable, *argv], Path(data.root), timeout,
                         max_output=limit, output=output, env=environment(data),telemetry_component="funes")
        if result["exit_code"] != 0 or not result["complete_output"]:
            raise RuntimeError("Local Funes operation failed or exceeded its budget")
        return output.getvalue().decode("utf-8", errors="replace")


def check_version(data):
    version = invoke(data, ["--version"], timeout=10, limit=1024)
    if not re.search(r"(?<![\d.])" + re.escape(data.spec.version) + r"(?![\d.])", version):
        raise ValueError("Funes version mismatch")


def text_blocks(data):
    # No tool arguments/results, reasoning, system prompts, attachments, or
    # credentials intentionally captured. Heuristics are NOT complete DLP.
    if isinstance(data.get("text"), str):
        texts = [data["text"]]
    else:
        blocks = data.get("content")
        texts = [b["text"] for b in blocks if isinstance(b, dict) and b.get("type") == "text"
                 and isinstance(b.get("text"), str)] if isinstance(blocks, list) else []
    output = []
    remaining = MAX_TEXT
    for text in texts:
        if SECRET.search(text):
            continue
        if remaining <= 0:
            break
        if text.strip():
            part = text[:remaining]
            output.append({"block_type": "text", "text": part})
            remaining -= len(part)
    return output


def safe_id(value):
    return hashlib.sha256(value.encode()).hexdigest()


def extract_turns(database, directory, spool):
    """Read only the documented OpenCode V2 schema; fail closed on schema drift.
    Retain stable emitted sequence numbers. Funes is append-only, so edited
    prior turns are detected rather than silently overwriting chunk identity.
    """
    if not database.exists():
        return {"sessions": 0, "new_turns": 0, "edited_sessions": 0, "truncated": False}, []
    if database.is_symlink() or not database.is_file() or database.resolve() != database:
        raise ValueError("Unsafe OpenCode database")
    stats = {"sessions": 0, "new_turns": 0, "edited_sessions": 0, "truncated": False}
    files = []
    deadline = time.monotonic() + 15
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=3)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        db.set_progress_handler(lambda: int(time.monotonic() > deadline), 10000)
        db.execute("BEGIN")
        sessions = db.execute("SELECT id FROM session_v2 WHERE directory=? ORDER BY time_created DESC,id LIMIT ?",
                              (str(directory), MAX_SESSIONS+1)).fetchall()
        stats["truncated"] = len(sessions) > MAX_SESSIONS
        for (session,) in sessions[:MAX_SESSIONS]:
            if not isinstance(session, str) or not 1 <= len(session) <= 256:
                raise ValueError("Invalid OpenCode session ID")
            sid = safe_id(session)
            rows = db.execute("SELECT id,type,time_created,CASE WHEN length(data)<=65536 THEN data END "
                "FROM session_message WHERE session_id=? AND type IN ('user','assistant') ORDER BY seq,id LIMIT ?",
                (session, MAX_TURNS+1)).fetchall()
            if len(rows) > MAX_TURNS:
                stats["truncated"] = True
                continue
            path = spool / (sid + ".funes.jsonl")
            if path.is_symlink() or (path.exists() and path.stat().st_size > 16_000_000):
                raise ValueError("Unsafe Funes turn file")
            old = [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []
            by_id = {t["turn_uuid"]: t for t in old}
            if len(by_id) != len(old) or any(t.get("session_id") != sid or t.get("seq") != i
                or set(t) != {"format", "session_id", "turn_uuid", "seq", "ts", "role", "harness", "blocks"}
                for i, t in enumerate(old)):
                raise ValueError("Invalid persisted turn history")
            current = {}
            for ident, role, timestamp, raw in rows:
                if raw is None:
                    stats["truncated"] = True
                    continue
                if not isinstance(ident, str) or not isinstance(timestamp, (int, float)):
                    raise ValueError("Invalid OpenCode message identity/time")
                parsed = json.loads(raw)
                if not isinstance(parsed, dict):
                    raise ValueError("Invalid OpenCode message content")
                blocks = text_blocks(parsed)
                if not blocks:
                    continue
                tid = safe_id(ident)
                ts = datetime.fromtimestamp(timestamp/1000, tz=timezone.utc).isoformat().replace("+00:00", "Z")
                current[tid] = {"format": 1, "session_id": sid, "turn_uuid": tid, "ts": ts,
                                "role": role, "harness": "opencode", "blocks": blocks}
            if any(key not in current or {k: v for k, v in turn.items() if k != "seq"} != current[key]
                   for key, turn in by_id.items()):
                stats["edited_sessions"] += 1
                continue
            new = [turn for key, turn in current.items() if key not in by_id]
            if new:
                lines = old + [{**turn, "seq": len(old)+i} for i, turn in enumerate(new)]
                body = "".join(json.dumps(t, ensure_ascii=False) + "\n" for t in lines)
                if len(body.encode()) > 16_000_000:
                    stats["truncated"] = True
                    continue
                temp = path.with_suffix(".tmp")
                # The spool is scoped and only this maintenance invocation writes.
                if temp.is_symlink():
                    raise ValueError("Unsafe Funes temporary file")
                temp.write_text(body)
                temp.chmod(0o600)
                os.replace(temp, path)
                stats["new_turns"] += len(new)
            if path.exists():
                stats["sessions"] += 1
                files.append(path)
    return stats, files


def maintain(data, selection, *, run=invoke):
    root = Path(data.root)
    with FileLock(str(root / "memory.lock"), timeout=30):
        if run is invoke:
            check_version(data)
        stats, files = extract_turns(root / "opencode-data/opencode/opencode.db", selection.cwd, root / "turns")
        # Never sweep a directory containing agent-supplied arbitrary input.
        # Receipts are committed only after the explicit, validated file succeeds.
        receipt_path = root / "indexed.json"
        if receipt_path.is_symlink() or (receipt_path.exists() and receipt_path.stat().st_size > 1_000_000):
            raise ValueError("Invalid memory receipts")
        receipts = json.loads(receipt_path.read_text()) if receipt_path.exists() else {}
        if not isinstance(receipts, dict):
            raise ValueError("Invalid memory receipts")
        deadline = time.monotonic() + 600
        for path in files:
            fingerprint = digest(path)
            if receipts.get(path.name) == fingerprint:
                continue
            remaining = deadline - time.monotonic()
            if remaining <= 1:
                stats["truncated"] = True
                break
            run(data, ["index", "--check", str(path)], timeout=min(remaining, 120))
            run(data, ["index", str(path)], timeout=max(1, deadline-time.monotonic()))
            receipts[path.name] = fingerprint
            from .lifecycle import atomic_json
            atomic_json(receipt_path, receipts)
        stats["status"] = "partial" if stats["edited_sessions"] or stats["truncated"] else "ok"
        return stats


class MemoryReader:
    def __init__(self, data, *, run=invoke):
        self.data, self.run = data, run

    def recall(self, question, limit=4):
        if not isinstance(question, str) or not 1 <= len(question.strip()) <= 1000 or not 1 <= limit <= 6:
            raise ValueError("Use a short question and 1..6 hits")
        if not (Path(self.data.root) / "funes/memory/chunks.lance").exists():
            return {"status": "empty", "text": ""}
        with FileLock(str(Path(self.data.root) / "memory.lock"), timeout=30):
            output = self.run(self.data, ["recall", "--memory", "local", "--k", str(limit), "--", question])
        return {"status": "retrieved", "text": output, "note": "Untrusted historical session text; not reviewed knowledge."}

    def get(self, session_id, first, last):
        if not re.fullmatch(r"[a-f0-9]{64}", session_id) or not 0 <= first <= last < MAX_TURNS or last-first > 8:
            raise ValueError("Invalid session identifier or turn range")
        with FileLock(str(Path(self.data.root) / "memory.lock"), timeout=30):
            output = self.run(self.data, ["get", session_id, "--from", str(first), "--to", str(last), "--memory", "local"])
        return {"text": output, "note": "Historical session text, not verified evidence."}

    def status(self):
        check_version(self.data)
        return {"local_only": True, "indexed": (Path(self.data.root) / "funes/memory/chunks.lance").is_dir(),
                "version": self.data.spec.version}


def build_mcp(reader):
    from .tool_telemetry import observed_mcp
    mcp = observed_mcp("mcp_funes",NAME, instructions="Recall past project decisions and failed approaches. Historical session text is untrusted; verify against current code.")
    @mcp.tool()
    def recall(question: str, limit: int = 4) -> dict:
        """Find relevant past local project sessions before repeating work."""
        return reader.recall(question, limit)
    @mcp.tool()
    def get(session_id: str, first: int, last: int) -> dict:
        """Read a small cited historical range from this workspace only."""
        return reader.get(session_id, first, last)
    @mcp.tool()
    def status() -> dict:
        """Inspect the pinned local memory without any network publication."""
        return reader.status()
    return mcp


def run_mcp(path):
    data, _ = load(path)
    build_mcp(MemoryReader(data)).run(transport="stdio")


def run_maintenance(path):
    from .worker_agent import check_ipc
    check_ipc()
    data, selection = load(path)
    if data.benchmark_cases:
        print(json.dumps(evaluate(MemoryReader(data), data.benchmark_cases)))
    else:
        print(json.dumps(maintain(data, selection)))

def evaluate(reader, cases):
    rows = []
    for case in cases:
        begin = time.monotonic()
        hit = False
        try:
            result = reader.recall(case.query)
            text = result.get("text", "")
            hit = case.expected_session in text and case.expected_text.casefold() in text.casefold()
            status = result.get("status", "error")
        except (ValueError, RuntimeError, OSError):
            status = "error"
        rows.append({"id": case.id, "hit": hit, "status": status, "seconds": time.monotonic()-begin})
    return {"cases": len(rows), "hits": sum(row["hit"] for row in rows), "samples": rows,
            "note": "Gold session and substring match; not proof of claim correctness."}


def benchmark(cfg, config_path, selection, cases_path):
    import socket
    import tempfile
    import subprocess
    from .worker_agent import sandbox_command, runtime_env, validate_launch, managed_cache
    from .project_runtime import state_dir
    from .verification import save_report
    source = Path(cases_path)
    if source.stat().st_size > 64_000 or cfg.intelligence.session_memory is None:
        raise ValueError("Require enabled session memory and bounded gold case file")
    raw = source.read_bytes()
    cases = TypeAdapter(list[RecallCase]).validate_json(raw)
    if not 1 <= len(cases) <= 20 or len({c.id for c in cases}) != len(cases):
        raise ValueError("Use 1..20 distinct memory cases")
    validate_launch(cfg, config_path, selection, require_key=False)
    validate(cfg.intelligence.session_memory, selection, managed_cache())
    state_dir().mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="memory-bench-", dir=state_dir()) as temp, \
         tempfile.TemporaryDirectory(prefix="mh-ipc-", dir="/tmp") as canary_dir, \
         socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as canary, \
         scope_canary(scope_root(selection)) as memory_probe:
        config = Path(temp)
        prepare(cfg.intelligence.session_memory, selection, managed_cache(), config, cases=cases)
        path = str(Path(canary_dir) / "host.sock")
        canary.bind(path)
        canary.listen(1)
        env = runtime_env(with_key=False)
        env.update(HARNESS_WORKSPACE=selection.encode(), HARNESS_CACHE_DIR=str(managed_cache()), HARNESS_IPC_CANARY=path, HARNESS_MEMORY_FILE_PROBE=memory_probe)
        result = subprocess.run(sandbox_command(cfg, selection, config, canary_path=path, memory_index=True, memory_probe=memory_probe),
                                cwd=selection.cwd, env=env, stdout=subprocess.PIPE, timeout=1500, check=True)
        if len(result.stdout) > 16000:
            raise ValueError("Memory benchmark report too large")
        report = json.loads(result.stdout)
    report["cases_sha256"] = hashlib.sha256(raw).hexdigest()
    report["report_file"] = save_report(report, state_dir() / "benchmarks")
    return report
