"""Project-local, download-only broker for public npm and PyPI artifacts.

The trusted worker owns a private AF_UNIX listener. The sandbox receives one
connect-only capability, not a registry/domain grant, shell or host filesystem
access. Only typed coordinates are accepted; all upstream URLs are fixed or
validated registry artifact URLs. Nothing is executed or extracted here.
"""
from contextlib import contextmanager
import base64
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import socket
import socketserver
import tempfile
from threading import Thread
import time
from typing import Literal
from urllib.parse import quote, unquote, urlsplit
from uuid import UUID

import httpx
from pydantic import BaseModel, ConfigDict, Field

MAX_METADATA = 2 * 1024 * 1024
MAX_ARTIFACT = 32 * 1024 * 1024
MAX_SESSION_BYTES = 128 * 1024 * 1024
MAX_REQUESTS = 64
MAX_LINE = 4096
NPM_NAME = re.compile(r"(?:@[a-z0-9][a-z0-9._-]{0,63}/)?[a-z0-9][a-z0-9._-]{0,100}\Z")
PYPI_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,100}\Z")
NPM_VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+(?:-[A-Za-z0-9.-]+)?(?:\+[A-Za-z0-9.-]+)?\Z")
PYPI_VERSION = re.compile(r"[0-9][A-Za-z0-9.+!_-]{0,62}\Z")
WHEEL_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.+-]{0,220}\.whl\Z")


class PackageRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    source: Literal["npm", "pypi"]
    name: str = Field(min_length=1, max_length=170)
    version: str = Field(min_length=1, max_length=64)
    filename: str | None = Field(default=None, max_length=225)
    trace_id: UUID | None = None
    parent_span_id: UUID | None = None


class Artifact(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    source: Literal["npm", "pypi"]
    name: str
    version: str
    filename: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.+-]{0,230}$")
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    size: int = Field(ge=1, le=MAX_ARTIFACT)


def normalized(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def valid_url(value, host, path=None):
    if not isinstance(value, str) or len(value) > 1024:
        raise ValueError("Invalid registry artifact URL")
    url = urlsplit(value)
    if (url.scheme != "https" or url.hostname != host or url.netloc != host
            or url.username or url.password or url.query or url.fragment):
        raise ValueError("Registry artifact URL is outside the approved origin")
    decoded = unquote(url.path, errors="strict")
    if any(part in (".", "..") for part in decoded.split("/")) or "\\" in decoded:
        raise ValueError("Invalid registry artifact path")
    if path is not None and decoded != path:
        raise ValueError("Registry artifact does not match the requested coordinate")
    return value


def bounded_get(http, url, limit, deadline, *, metadata=False, charge=lambda n: None):
    data = bytearray()
    headers = {"Accept": "application/json" if metadata else "application/octet-stream",
               "Accept-Encoding": "identity"}
    with http.stream("GET", url, headers=headers) as response:
        response.raise_for_status()
        if response.headers.get("content-encoding", "identity") not in ("", "identity"):
            raise ValueError("Unexpected registry response encoding")
        for chunk in response.iter_bytes():
            charge(len(chunk))
            if time.monotonic() > deadline or len(data) + len(chunk) > limit:
                raise ValueError("Registry response exceeds time or byte budget")
            data.extend(chunk)
    if not data:
        raise ValueError("Empty registry response")
    return bytes(data)


def acquire(request, *, transport=None, max_bytes=MAX_ARTIFACT, charge=lambda n: None):
    """Resolve and verify a single artifact; no dependency resolver or scripts."""
    request = PackageRequest.model_validate(request)
    deadline = time.monotonic() + 40
    with httpx.Client(timeout=httpx.Timeout(10), trust_env=False, follow_redirects=False,
                      transport=transport) as http:
        if request.source == "npm":
            if not NPM_NAME.fullmatch(request.name) or (request.version != "latest" and not NPM_VERSION.fullmatch(request.version)) or request.filename is not None:
                raise ValueError("Use a public npm package name and exact semver or latest")
            url = "https://registry.npmjs.org/" + quote(request.name, safe="") + "/" + quote(request.version, safe="")
            meta = json.loads(bounded_get(http, url, MAX_METADATA, deadline, metadata=True, charge=charge))
            version = meta.get("version")
            if (meta.get("name") != request.name or not isinstance(version, str) or len(version) > 64
                    or not NPM_VERSION.fullmatch(version) or request.version not in (version, "latest")):
                raise ValueError("Invalid npm metadata")
            filename = request.name.rsplit("/", 1)[-1] + "-" + version + ".tgz"
            dist = meta["dist"]
            url = valid_url(dist["tarball"], "registry.npmjs.org", "/" + request.name + "/-/" + filename)
            integrity = dist.get("integrity", "")
            if not isinstance(integrity, str) or not integrity.startswith("sha512-"):
                raise ValueError("Registry did not provide SHA-512 artifact integrity")
            digest = base64.b64decode(integrity[7:], validate=True)
            if len(digest) != 64:
                raise ValueError("Invalid npm integrity")
            data = bounded_get(http, url, min(MAX_ARTIFACT, max_bytes), deadline, charge=charge)
            if not hmac.compare_digest(hashlib.sha512(data).digest(), digest):
                raise ValueError("npm artifact integrity mismatch")
        else:
            if not PYPI_NAME.fullmatch(request.name) or (request.version != "latest" and not PYPI_VERSION.fullmatch(request.version)):
                raise ValueError("Use a public PyPI name and exact version or latest")
            if request.filename is not None and not WHEEL_NAME.fullmatch(request.filename):
                raise ValueError("Only wheel filenames are supported")
            version_part = "" if request.version == "latest" else "/" + quote(request.version, safe="")
            url = "https://pypi.org/pypi/" + quote(request.name, safe="") + version_part + "/json"
            meta = json.loads(bounded_get(http, url, MAX_METADATA, deadline, metadata=True, charge=charge))
            version = meta["info"]["version"]
            if (normalized(meta["info"]["name"]) != normalized(request.name) or not isinstance(version, str)
                    or not PYPI_VERSION.fullmatch(version) or request.version not in (version, "latest")):
                raise ValueError("Invalid PyPI metadata")
            wheels = [r for r in meta.get("urls", []) if isinstance(r, dict)
                      and r.get("packagetype") == "bdist_wheel" and not r.get("yanked")
                      and isinstance(r.get("filename"), str) and WHEEL_NAME.fullmatch(r["filename"])]
            if request.filename is not None:
                wheels = [r for r in wheels if r["filename"] == request.filename]
            else:
                # Universal wheels only without a chosen platform artifact.
                wheels = [r for r in wheels if r["filename"].endswith("-none-any.whl")]
            if len(wheels) != 1:
                return {"error": "Select an exact non-yanked wheel filename (source distributions are disabled)",
                        "version": version, "wheels": [r["filename"] for r in meta.get("urls", [])
                        if isinstance(r, dict) and r.get("packagetype") == "bdist_wheel"
                        and not r.get("yanked") and isinstance(r.get("filename"), str)
                        and WHEEL_NAME.fullmatch(r["filename"])][:40]}, b""
            row = wheels[0]
            filename = row["filename"]
            url = valid_url(row["url"], "files.pythonhosted.org")
            if not re.fullmatch(r"/packages/[a-f0-9]{2}/[a-f0-9]{2}/[a-f0-9]+/" + re.escape(filename), unquote(urlsplit(url).path)):
                raise ValueError("Invalid PyPI wheel URL")
            expected = row["digests"]["sha256"]
            if not isinstance(expected, str) or not re.fullmatch(r"[a-f0-9]{64}", expected):
                raise ValueError("Invalid PyPI artifact integrity")
            if type(row.get("size")) is not int or not 1 <= row["size"] <= min(MAX_ARTIFACT, max_bytes):
                raise ValueError("PyPI wheel exceeds byte budget")
            data = bounded_get(http, url, min(row["size"], max_bytes), deadline, charge=charge)
            if len(data) != row["size"] or not hmac.compare_digest(hashlib.sha256(data).hexdigest(), expected):
                raise ValueError("PyPI artifact integrity mismatch")
    artifact = Artifact(source=request.source, name=request.name, version=version, filename=filename,
                        sha256=hashlib.sha256(data).hexdigest(), size=len(data))
    return artifact.model_dump(), data


class Broker(socketserver.UnixStreamServer):
    def __init__(self, path, sources, *, transport=None):
        self.sources = frozenset(sources)
        self.transport = transport
        self.attempts = 0
        self.bytes = 0
        super().__init__(path, Handler)

    def charge(self, length):
        # Charge transferred metadata and failed/corrupt downloads, not just
        # artifacts successfully returned to the agent.
        self.bytes += length
        if self.bytes > MAX_SESSION_BYTES:
            raise ValueError("Session package transfer budget exhausted")


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        server = self.server
        from .project_runtime import component_event
        try:
            # One request per connection. A client dripping bytes cannot
            # indefinitely hold the owner open.
            deadline = time.monotonic() + 4
            line = bytearray()
            while b"\n" not in line and len(line) <= MAX_LINE:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ValueError("Package request deadline")
                self.request.settimeout(remaining)
                chunk = self.rfile.read1(MAX_LINE + 1 - len(line))
                if not chunk:
                    break
                line.extend(chunk)
            self.request.settimeout(4)
            if len(line) > MAX_LINE or not line.endswith(b"\n") or line.count(b"\n") != 1:
                raise ValueError("Invalid package request")
            request = PackageRequest.model_validate_json(line)
            if server.attempts >= MAX_REQUESTS or server.bytes >= MAX_SESSION_BYTES:
                component_event("package_budget", "denied", component="packages",
                                trace=request.trace_id,parent_span_id=request.parent_span_id)
                raise ValueError("Session package budget exhausted")
            server.attempts += 1
            if request.source not in server.sources:
                component_event("package_source", "denied", component="packages",
                                trace=request.trace_id,parent_span_id=request.parent_span_id)
                raise ValueError("Package source not approved for this project")
            from .project_runtime import host_span
            with host_span("packages", "package_" + request.source,
                           trace_id=request.trace_id, parent_span_id=request.parent_span_id) as span:
                result, data = acquire(request, transport=server.transport,
                                       max_bytes=MAX_SESSION_BYTES - server.bytes, charge=server.charge)
                if not data:
                    span["outcome"] = "incomplete"
                self.wfile.write(json.dumps(result, separators=(",", ":")).encode() + b"\n")
                if data:
                    self.wfile.write(data)
        except (ValueError, KeyError, TypeError, OSError, httpx.HTTPError):
            # No upstream URL, response text, credentials, query, or local path.
            try:
                self.wfile.write(b'{"error":"Package unavailable, invalid, denied or exceeds budget"}\n')
            except OSError:
                pass


@contextmanager
def serve_packages(sources, *, transport=None):
    if not sources:
        yield None
        return
    with tempfile.TemporaryDirectory(prefix="mh-packages-", dir="/tmp") as folder:
        path = str(Path(folder) / "broker.sock")
        with Broker(path, sources, transport=transport) as server:
            os.chmod(path, 0o600)
            thread = Thread(target=server.serve_forever, kwargs={"poll_interval": .1}, daemon=True)
            thread.start()
            try:
                yield path
            finally:
                server.shutdown()
                thread.join()


def download(socket_path, cache, source, name, version, filename=None):
    """Untrusted sandbox client; verifies the artifact again and stores locally."""
    from .tool_telemetry import trace_headers
    headers = trace_headers()
    trace = headers.get("X-Harness-Trace")
    parent = headers.get("X-Harness-Parent-Span")
    request = PackageRequest(source=source, name=name, version=version, filename=filename,
                             trace_id=UUID(trace) if trace else None,
                             parent_span_id=UUID(parent) if parent else None)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(55)
        conn.connect(socket_path)
        conn.sendall(request.model_dump_json().encode() + b"\n")
        with conn.makefile("rb") as stream:
            header = stream.readline(MAX_LINE * 4 + 1)
            if not header.endswith(b"\n") or len(header) > MAX_LINE * 4:
                raise ValueError("Invalid package response")
            result = json.loads(header)
            if "error" in result:
                return result
            artifact = Artifact.model_validate(result)
            if (artifact.source != source or artifact.name != name or version not in ("latest", artifact.version)
                    or (filename is not None and artifact.filename != filename)):
                raise ValueError("Mismatched package identity")
            data = stream.read(artifact.size + 1)
            if len(data) != artifact.size or not hmac.compare_digest(hashlib.sha256(data).hexdigest(), artifact.sha256):
                raise ValueError("Package verification failed")
    root = Path(cache).resolve() / "packages"
    target = root / artifact.sha256
    target.mkdir(mode=0o700, parents=True, exist_ok=True)
    if target.resolve() != target:
        raise ValueError("Unsafe package cache")
    path = target / artifact.filename
    fd, temp = tempfile.mkstemp(prefix=".package-", dir=target)
    try:
        with os.fdopen(fd, "wb") as file:
            file.write(data)
        os.replace(temp, path)
    finally:
        Path(temp).unlink(missing_ok=True)
    return {**result, "path": str(path),
            "note": "Verified public artifact, not installed or executed; dependencies are not resolved."}
