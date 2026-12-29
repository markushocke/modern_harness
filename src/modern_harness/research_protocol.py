"""Shared public research trust-boundary checks and bounded JSON transport."""
import hashlib
import json
import re
from urllib.parse import urlsplit

from .research import DOCUMENT_TYPES, MAX_BODY, public_query, public_url

# Defense in depth, not a proof of non-disclosure.
_SECRET = re.compile(r"(?i)(?:api[_ -]?key|password|passwd|secret|access[_ -]?token|authorization|credential)\s*[:=]|"
                     r"\bbearer\s+\S+|-----BEGIN [A-Z ]*PRIVATE KEY-----|\b(?:sk-[a-z0-9_-]{12,}|"
                     r"gh[pousr]_[a-z0-9]{12,}|mh-session-[a-z0-9_-]{12,}|AKIA[A-Z0-9]{16})\b")
_PATH_OR_ADDRESS = re.compile(r"(?i)(?:https?|file|ssh)://|(?:^|\s)(?:/|[A-Z]:[\\/])\S+|"
                              r"\b[\w.+-]+@[\w.-]+\.[a-z]{2,}\b|\b(?:\d{1,3}\.){3}\d{1,3}\b|"
                              r"\b[\w.-]+\.(?:local|internal|lan|home|localhost)\b")
_TOKEN = re.compile(r"[A-Za-z0-9_-]{25,}")


def blocked(value, policy, credentials=(), *, check_terms=True):
    lowered = value.casefold()
    return (_SECRET.search(value) is not None
            or (check_terms and any(term.casefold() in lowered for term in policy.private_terms))
            or any(secret and len(secret) >= 8 and secret.casefold() in lowered for secret in credentials))


def safe_query(value, policy, credentials=()):
    if not isinstance(value, str):
        raise ValueError("Invalid query proposal")
    query = public_query(value)
    if (blocked(query, policy, credentials) or _PATH_OR_ADDRESS.search(query) or _TOKEN.search(query)
            or not all(c.isalnum() or c in " -+.#:_" for c in query)
            or len(query.split()) > 18 or len(query) > 160
            or any(c in query for c in ("::", "__"))):
        raise ValueError("Potential private data or non-search syntax in proposed query")
    return query


def tokens(text):
    return {w for w in re.findall(r"[^\W_]{3,}", text.casefold()) if w not in {
        "the", "and", "for", "with", "from", "what", "how", "der", "die", "das", "und", "mit", "für", "wie", "ist"}}


def checked_document(doc, expected=None):
    # Retention/export reuses exactly the same validation; no model-supplied
    # URL is ever fetched, and no search-result query parameters are followed.
    for url in (doc.requested_url, doc.canonical_url):
        public_url(url)
        if urlsplit(url).query:
            raise ValueError("Dynamic public reference must not carry a query string")
    if (expected is not None and doc.requested_url != expected or
            doc.retrieved_at.utcoffset() is None or doc.content_type not in DOCUMENT_TYPES or
            hashlib.sha256(doc.text.encode()).hexdigest() != doc.text_sha256):
        raise ValueError("Invalid public document provenance")
    return doc


async def post_json(http, endpoint, payload, limit=MAX_BODY):
    async with http.stream("POST", endpoint, json=payload) as response:
        response.raise_for_status()
        raw = bytearray()
        async for part in response.aiter_bytes():
            raw.extend(part)
            if len(raw) > limit:
                raise ValueError("Research response exceeds byte budget")
    return json.loads(raw)




def record_usage(discovery, state, response, prefix, maximum):
    """Report only validated provider counters, never hidden reasoning or text."""
    usage = response.get("usage")
    if not isinstance(usage, dict):
        return False
    for name, bound in (("prompt_tokens", 262144), ("completion_tokens", maximum)):
        value = usage.get(name)
        if type(value) is int and 0 <= value <= bound:
            discovery.count(state, prefix + "_" + name, value)
    details = usage.get("completion_tokens_details")
    reasoning = details.get("reasoning_tokens") if isinstance(details, dict) else None
    if type(reasoning) is int and 0 < reasoning <= maximum:
        discovery.count(state, prefix + "_reasoning_reported")
        discovery.count(state, prefix + "_reasoning_tokens", reasoning)
        return True
    return False
