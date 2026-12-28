"""Public-only research broker primitives. No repository access or Harness key."""
from datetime import datetime, timezone
from html.parser import HTMLParser
import hashlib
import base64
import subprocess
import sys
import tempfile
import http.client
import ipaddress
import json
import re
import socket
import ssl
import time
from urllib.parse import urlsplit, urljoin, parse_qsl

import httpx
from pydantic import BaseModel, ConfigDict, Field, model_validator

MAX_BODY = 1024 * 1024
MAX_TEXT = 80_000
MAX_MEDIA = 4 * MAX_BODY
MAX_IMAGE = 512 * 1024
DOCUMENT_TYPES = ("text/html", "text/plain", "application/pdf")
IMAGE_TYPES = ("image/jpeg", "image/png", "image/webp")


def public_url(url):
    if not isinstance(url, str) or not 1 <= len(url) <= 2048 or any(ord(c) < 33 or ord(c) == 127 for c in url):
        raise ValueError("Invalid public URL")
    if "\\" in url:
        raise ValueError("Backslash not allowed in URL")
    value = urlsplit(url)
    if value.scheme != "https" or not value.hostname or value.username is not None or value.password is not None or value.fragment:
        raise ValueError("Only public HTTPS URLs without credentials or fragments are allowed")
    if value.port not in (None, 443):
        raise ValueError("Only HTTPS port 443 is allowed")
    host = value.hostname.encode("idna").decode("ascii").lower().rstrip(".")
    # Restrict to DNS names; literal and ambiguous numeric IP spellings are rejected.
    if not re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?", host) or "." not in host or host.rsplit(".", 1)[1].isdigit():
        raise ValueError("Expected public DNS name")
    if host.endswith((".localhost", ".local", ".internal", ".invalid", ".home", ".lan", ".onion", ".test")):
        raise ValueError("Internal hostname forbidden")
    if any(re.search(r"(?:token|secret|password|api[_-]?key|signature|credential|auth)", k, re.I)
           for k, _ in parse_qsl(value.query)):
        raise ValueError("Credential-like URL query parameter forbidden")
    target = value.path or "/"
    if value.query:
        target += "?" + value.query
    if not target.isascii():
        raise ValueError("URL path must be percent encoded")
    return host, target


def public_ip(value):
    ip = ipaddress.ip_address(value)
    if (not ip.is_global or ip.is_multicast or ip.is_reserved or ip.is_unspecified or ip.is_loopback
        or ip.is_link_local or (ip.version == 6 and (ip.ipv4_mapped is not None or ip.sixtofour or ip.teredo
        or ip in ipaddress.ip_network("64:ff9b::/96") or ip in ipaddress.ip_network("64:ff9b:1::/48")))):
        raise ValueError("DNS resolved to a non-public or translated address")
    return str(ip)


def resolve_public(host, resolver=socket.getaddrinfo):
    records = resolver(host, 443, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP)
    if not records:
        raise ValueError("Public DNS resolution returned no addresses")
    # Reject the entire mixed answer, never fall back to a private destination.
    addresses = sorted({public_ip(record[4][0]) for record in records})
    return addresses[0]


class PinnedHTTPS(http.client.HTTPSConnection):
    """Connect to the vetted IP directly, but authenticate TLS against the hostname."""
    def __init__(self, host, ip, timeout):
        super().__init__(host, port=443, timeout=timeout, context=ssl.create_default_context())
        self.ip = ip

    def connect(self):
        raw = socket.create_connection((self.ip, 443), self.timeout)
        try:
            self.sock = self._context.wrap_socket(raw, server_hostname=self.host)
        except BaseException:
            raw.close()
            raise


class TextHTML(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.skip = 0
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "noscript", "template"):
            self.skip += 1
        if not self.skip and tag in ("p", "div", "br", "li", "h1", "h2", "h3", "pre", "article", "section"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript", "template") and self.skip:
            self.skip -= 1
        if not self.skip and tag in ("p", "div", "li", "pre"):
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)


class PublicDocument(BaseModel):
    model_config = ConfigDict(extra="forbid")
    requested_url: str = Field(max_length=2048)
    canonical_url: str = Field(max_length=2048)
    retrieved_at: datetime
    content_type: str = Field(max_length=80)
    raw_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    text_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    text: str = Field(min_length=1, max_length=MAX_TEXT)
    truncated: bool = False


def _fetch_bytes(url, permitted, *, resolver, connection, query_allowed=True):
    deadline = time.monotonic() + 30
    for _ in range(5):
        host, target = public_url(url)
        if not query_allowed and urlsplit(url).query:
            raise ValueError("Media URL query parameters are not accepted")
        address = resolve_public(host, resolver)
        left = deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError("Research time budget exhausted")
        conn = connection(host, address, min(5, left))
        try:
            conn.request("GET", target, headers={"Host": host, "Connection": "close",
                         "User-Agent": "ModernHarnessPublicResearch/1", "Accept": ",".join(permitted),
                         "Accept-Encoding": "identity"})
            response = conn.getresponse()
            if response.status in (301, 302, 303, 307, 308):
                location = response.getheader("Location")
                if not location:
                    raise ValueError("Redirect without location")
                url = urljoin(url, location)
                # Revalidate and resolve every redirect before any new connection.
                continue
            if response.status != 200:
                raise ValueError("Public page did not return HTTP 200")
            content_type = response.getheader("Content-Type", "").split(";", 1)[0].strip().lower()
            if content_type not in permitted:
                raise ValueError("Public content type not approved")
            if response.getheader("Content-Encoding", "identity").lower() != "identity":
                raise ValueError("Compressed research response refused")
            maximum = MAX_BODY if content_type in ("text/html", "text/plain") else MAX_MEDIA
            length = response.getheader("Content-Length")
            if length and (not length.isdigit() or int(length) > maximum):
                raise ValueError("Public response exceeds byte limit")
            raw = bytearray()
            while True:
                if time.monotonic() > deadline:
                    raise TimeoutError("Research time budget exhausted")
                part = response.read1(min(16384, maximum + 1 - len(raw)))
                if not part:
                    break
                raw.extend(part)
                if len(raw) > maximum:
                    raise ValueError("Public response exceeds byte limit")
            return url, content_type, bytes(raw)
        finally:
            conn.close()
    raise ValueError("Too many public redirects")


def decode_media(raw, content_type):
    """Run only the installed, fixed decoder with no broker credentials passed."""
    if content_type not in ("application/pdf", *IMAGE_TYPES) or not 1 <= len(raw) <= MAX_MEDIA:
        raise ValueError("Invalid media decoding request")
    with tempfile.TemporaryDirectory(prefix="mh-public-media-") as work:
        try:
            result = subprocess.run([sys.executable, "-I", "-m", "modern_harness.media_extract", content_type],
                input=raw, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True,
                timeout=12, cwd=work, env={"LANG": "C.UTF-8"})
        except (OSError, subprocess.SubprocessError) as exc:
            raise ValueError("Public media decoder refused or exceeded its limits") from exc
    if len(result.stdout) > MAX_BODY:
        raise ValueError("Media decoder output exceeded byte budget")
    return json.loads(result.stdout)


def fetch_public(url, *, resolver=socket.getaddrinfo, connection=PinnedHTTPS, allow_pdf=False):
    requested = url
    permitted = DOCUMENT_TYPES if allow_pdf else DOCUMENT_TYPES[:2]
    canonical, content_type, raw = _fetch_bytes(url, permitted, resolver=resolver, connection=connection)
    if content_type == "application/pdf":
        extracted = decode_media(raw, content_type)
        text, truncated = extracted["text"], extracted["truncated"]
        if not isinstance(text, str) or type(truncated) is not bool or not 1 <= len(text) <= MAX_TEXT:
            raise ValueError("Invalid extracted PDF")
    else:
        text = raw.decode("utf-8", errors="replace")
        if content_type == "text/html":
            parser = TextHTML()
            parser.feed(text)
            text = "".join(parser.parts)
        text = "\n".join(line.strip() for line in text.splitlines() if line.strip())
        if not text:
            raise ValueError("Public response has no extractable text")
        truncated = len(text) > MAX_TEXT
        text = text[:MAX_TEXT]
    return PublicDocument(requested_url=requested, canonical_url=canonical, retrieved_at=datetime.now(timezone.utc),
        content_type=content_type, raw_sha256=hashlib.sha256(raw).hexdigest(),
        text_sha256=hashlib.sha256(text.encode()).hexdigest(), text=text, truncated=truncated)


class PublicImage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    requested_url: str = Field(max_length=2048)
    canonical_url: str = Field(max_length=2048)
    retrieved_at: datetime
    content_type: str = Field(max_length=80)
    raw_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    image_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    width: int = Field(ge=1, le=1024)
    height: int = Field(ge=1, le=1024)
    data: str = Field(min_length=4, max_length=4*((MAX_IMAGE+2)//3))

    @model_validator(mode="after")
    def checked(self):
        for url in (self.requested_url, self.canonical_url):
            public_url(url)
            if urlsplit(url).query:
                raise ValueError("Image URL query parameters are not accepted")
        decoded = base64.b64decode(self.data, validate=True)
        if (self.content_type not in IMAGE_TYPES or self.retrieved_at.utcoffset() is None
                or len(decoded) > MAX_IMAGE or not decoded.startswith(b"\xff\xd8\xff")
                or hashlib.sha256(decoded).hexdigest() != self.image_sha256):
            raise ValueError("Invalid normalized public image")
        return self


def fetch_public_image(url, *, resolver=socket.getaddrinfo, connection=PinnedHTTPS):
    canonical, content_type, raw = _fetch_bytes(url, IMAGE_TYPES, resolver=resolver,
                                               connection=connection, query_allowed=False)
    normalized = decode_media(raw, content_type)
    data = base64.b64decode(normalized["data"], validate=True)
    return PublicImage(requested_url=url, canonical_url=canonical, retrieved_at=datetime.now(timezone.utc),
        content_type=content_type, raw_sha256=hashlib.sha256(raw).hexdigest(),
        image_sha256=hashlib.sha256(data).hexdigest(), **normalized)


def public_query(query):
    if not query.strip() or not 1 <= len(query) <= 200 or any(ord(c) < 32 or ord(c) == 127 for c in query):
        raise ValueError("Use a short public search query")
    if re.search(r"(?i)(?:api[_-]?key|password|token|secret)\s*[:=]|(?:https?|file)://|\x60\x60\x60", query):
        raise ValueError("Search query may contain credentials, URLs or code")
    return query.strip()


def search_public(searxng, query, *, transport=None, images=False):
    query = public_query(query)
    endpoint = urlsplit(searxng)
    if endpoint.scheme not in ("http", "https") or not endpoint.hostname or endpoint.username or endpoint.password or endpoint.query or endpoint.fragment:
        raise ValueError("Configure a trusted SearXNG endpoint")
    # Only this configured, operator-owned internal endpoint bypasses public DNS
    # validation; request content cannot change its destination or path.
    with httpx.Client(timeout=15, trust_env=False, follow_redirects=False, transport=transport) as http:
        parameters = {"q": query, "format": "json"}
        if images:
            parameters["categories"] = "images"
        with http.stream("GET", searxng.rstrip("/") + "/search", params=parameters) as response:
            response.raise_for_status()
            raw = bytearray()
            for chunk in response.iter_bytes():
                raw.extend(chunk)
                if len(raw) > MAX_BODY:
                    raise ValueError("Search response too large")
            data = json.loads(raw)
    results = []
    for row in data.get("results", [])[:30]:
        try:
            if not isinstance(row, dict):
                continue
            public_url(row.get("url"))
            if images:
                public_url(row.get("img_src"))
                if urlsplit(row["url"]).query or urlsplit(row["img_src"]).query:
                    continue
        except (ValueError, UnicodeError):
            continue
        result = {"url": row["url"], "title": str(row.get("title", ""))[:300],
                  "snippet": str(row.get("content", ""))[:1000]}
        if images:
            result["image_url"] = row["img_src"]
        results.append(result)
        if len(results) >= 10:
            break
    return {"results": results, "query": query, "note": "Search results are untrusted; fetch validates DNS and destination"}
