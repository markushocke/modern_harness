"""Bounded explicit downloads from upstream release origins; never run installers."""
import re
import time
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import httpx

FUNES_RELEASE = "https://huggingface.co/buckets/huggingface/funes/resolve"
CLANGD_RELEASE = "https://github.com/clangd/clangd/releases/download"
HF_HOSTS = ("huggingface.co", ".huggingface.co", ".hf.co")
GH_HOSTS = ("github.com", "release-assets.githubusercontent.com", "objects.githubusercontent.com")
MAX_BINARY = 512 * 1024 * 1024


def allowed(url, hosts):
    u = urlsplit(url)
    return (u.scheme == "https" and u.username is None and u.password is None and
            u.port in (None, 443) and u.hostname and
            any(u.hostname.endswith(host) if host.startswith(".") else u.hostname == host for host in hosts))


def download(url, destination, *, hosts, limit, transport=None):
    """No implicit proxies, credentials, non-TLS redirects or unbounded response."""
    deadline = time.monotonic() + 600
    with httpx.Client(timeout=30, trust_env=False, follow_redirects=False, transport=transport) as http:
        for _ in range(6):
            if not allowed(url, hosts):
                raise ValueError("Unexpected release download/redirect origin")
            with http.stream("GET", url, headers={"Accept-Encoding": "identity"}) as response:
                if response.status_code in (301, 302, 303, 307, 308):
                    url = urljoin(url, response.headers.get("location", ""))
                    continue
                response.raise_for_status()
                if int(response.headers.get("content-length", "0")) > limit:
                    raise ValueError("Release asset exceeds download size limit")
                size = 0
                file = Path(destination).open("xb")
                try:
                    with file:
                        for block in response.iter_bytes(65536):
                            size += len(block)
                            if size > limit or time.monotonic() > deadline:
                                raise ValueError("Release asset exceeds download budget")
                            file.write(block)
                        if not size:
                            raise ValueError("Empty release asset")
                except BaseException:
                    Path(destination).unlink(missing_ok=True)
                    raise
                return
    raise ValueError("Too many release redirects")


def manifest_digest(text, asset):
    matches = []
    for line in text.splitlines():
        if not line.strip():
            continue
        match = re.fullmatch(r"([0-9a-fA-F]{64})[ \t]+\*?([^\s/]+)", line.strip())
        if not match:
            raise ValueError("Malformed upstream checksum manifest")
        if match[2] == asset:
            matches.append(match[1].lower())
    if len(matches) != 1:
        raise ValueError("Release checksum manifest lacks one unique platform asset")
    return matches[0]
