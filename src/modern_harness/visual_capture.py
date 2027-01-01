"""Fresh operator-defined artifact capture inside the managed worker sandbox.

The agent cannot supply commands, paths or model aliases. Only a fixed operator
spec is read from the ephemeral host-owned session configuration. The output is
transient and never indexed. The digest covers explicitly enrolled inputs only.
"""
import base64
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import stat
import tempfile

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .research import MAX_MEDIA, decode_media
from .verification import execute, succeeded


def relative_path(value):
    p = PurePosixPath(value)
    if (not value or not p.parts or len(value) > 400 or p.is_absolute() or str(p) != value
            or any(part in (".", "..") or part.startswith(".") for part in p.parts)
            or "\\" in value or ":" in value or any(ord(c) < 32 for c in value)):
        raise ValueError("Expected a bounded relative artifact path without hidden components")
    return value


class VisualCaptureSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    render: list[str] = Field(min_length=1, max_length=50)
    inputs: list[str] = Field(min_length=1, max_length=32)
    views: list[str] = Field(min_length=1, max_length=3)
    timeout_seconds: int = Field(default=60, ge=1, le=180)

    @model_validator(mode="after")
    def check(self):
        if (self.render.count("{output}") != 1
                or any(not x or len(x) > 4096 or "\0" in x for x in self.render)
                or "{output}" in self.render[0]):
            raise ValueError("Renderer argv needs one standalone {output} directory argument")
        for value in self.inputs + self.views:
            relative_path(value)
        if len(set(self.inputs)) != len(self.inputs) or len(set(self.views)) != len(self.views):
            raise ValueError("Duplicate capture input or view")
        if any(Path(v).suffix.lower() not in (".png", ".jpg", ".jpeg", ".webp") for v in self.views):
            raise ValueError("Expected PNG/JPEG/WebP capture views")
        return self


def read_regular(root, relative, limit):
    """Walk relative paths without following symlinks, including parent directories."""
    relative_path(relative)
    flags = os.O_RDONLY | os.O_NOFOLLOW
    fd = os.open(root, flags | os.O_DIRECTORY)
    try:
        parts = PurePosixPath(relative).parts
        for part in parts[:-1]:
            child = os.open(part, flags | os.O_DIRECTORY, dir_fd=fd)
            os.close(fd)
            fd = child
        leaf = os.open(parts[-1], flags | os.O_NONBLOCK, dir_fd=fd)
        with os.fdopen(leaf, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > limit:
                raise ValueError("Artifact input/view is not a bounded regular file")
            data = stream.read(limit + 1)
            if len(data) > limit:
                raise ValueError("Artifact input/view exceeded limit")
            return data
    finally:
        os.close(fd)


def input_digest(root, spec):
    columns = []
    remaining = 32 * 1024 * 1024
    for name in sorted(spec.inputs):
        raw = read_regular(root, name, min(8 * 1024 * 1024, remaining))
        remaining -= len(raw)
        columns.append((name, hashlib.sha256(raw).hexdigest()))
    return hashlib.sha256(json.dumps(columns, separators=(",", ":")).encode()).hexdigest()


def capture(root, spec):
    before = input_digest(root, spec)
    with tempfile.TemporaryDirectory(prefix=".harness-visual-", dir=root) as work:
        # A fresh unique output dir cannot accidentally contain a prior render.
        out = Path(work) / "views"
        out.mkdir(mode=0o700)
        home = Path(work) / "home"
        home.mkdir(mode=0o700)
        env = {k: v for k, v in os.environ.items() if k in ("PATH", "LANG", "LC_ALL", "LC_CTYPE")}
        env.update(HOME=str(home), XDG_CACHE_HOME=str(home), XDG_CONFIG_HOME=str(home),
                   XDG_DATA_HOME=str(home), XDG_RUNTIME_DIR=str(home), TMPDIR=str(home))
        argv = [str(out) if x == "{output}" else x for x in spec.render]
        result = execute(argv, root, spec.timeout_seconds, max_output=1024*1024, env=env,
                         telemetry_component="browser")
        if not succeeded(result):
            raise ValueError("Fresh renderer failed or exceeded its limits")
        views = []
        for name in spec.views:
            raw = read_regular(out, name, MAX_MEDIA)
            kind = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
                    ".webp": "image/webp"}[Path(name).suffix.lower()]
            media = decode_media(raw, kind)
            digest = hashlib.sha256(base64.b64decode(media["data"], validate=True)).hexdigest()
            views.append({**media, "digest": digest})
        if input_digest(root, spec) != before:
            raise ValueError("Enrolled artifact inputs changed during capture")
    return {"input_digest": before, "views": views}


def local_review(gateway, token, root, spec, *, timeout_seconds=910, transport=None):
    """Client for exactly the scoped gateway endpoints, not the research broker."""
    import re
    import httpx
    if not gateway.endswith("/v1") or not re.fullmatch(r"mh-session-[a-zA-Z0-9_-]{43}", token or ""):
        raise ValueError("Managed artifact review session required")
    endpoint = gateway.removesuffix("/v1") + "/internal/intelligence/session/artifact-review"

    def request(method, body=None):
        from .tool_telemetry import trace_headers
        with httpx.Client(timeout=timeout_seconds, follow_redirects=False, transport=transport,
                          headers={"Authorization": "Bearer " + token,**trace_headers()}) as http:
            with http.stream(method, endpoint, json=body) as response:
                response.raise_for_status()
                raw = bytearray()
                for part in response.iter_bytes():
                    raw.extend(part)
                    if len(raw) > 65536:
                        raise ValueError("Artifact review response exceeded limit")
                return json.loads(raw)

    def status():
        return request("GET")

    def render_and_review(review_id):
        current = status()
        if (current.get("review_id") != review_id or not current.get("remaining_rounds", 0) > 0):
            raise ValueError("No matching active review or round budget exhausted")
        payload = capture(root, spec)
        return request("POST", {"review_id": review_id, **payload})

    return status, render_and_review


def final_review(root, spec, audit, *, initial_digest=None):
    """Check that the last model-reviewed capture still describes the enrolled inputs."""
    if not isinstance(audit, dict):
        return {"verified": False, "status": "audit_unavailable"}
    if not audit.get("artifact_review"):
        # A missed planner decision must not turn changed enrolled visual
        # inputs into a successful session. No plan is acceptable only for
        # a demonstrably unchanged enrolled artifact.
        try:
            unchanged = initial_digest is not None and input_digest(root, spec) == initial_digest
        except (ValueError, OSError):
            unchanged = False
        return ({"status": "not_planned", "note": "No visual review requested; enrolled inputs unchanged"}
                if unchanged else {"verified": False, "status": "review_missing"})
    from .artifact_review import ReviewReceipt
    receipt = ReviewReceipt.model_validate(audit["artifact_review"])
    if receipt.status != "model_reviewed":
        return {"verified": False, "status": receipt.status, "round": receipt.round}
    try:
        unchanged = receipt.input_digest == input_digest(root, spec)
    except (ValueError, OSError):
        unchanged = False
    return {"verified": unchanged, "status": "model_reviewed" if unchanged else "stale_capture",
            "round": receipt.round, "enrolled_inputs_unchanged": unchanged,
            "note": "Advisory visual review only, not functional correctness or signed attestation."}
