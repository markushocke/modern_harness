"""Read-only, public-scope research adapter for persisted source fragments.

Neither semantic rank nor an approved lesson replaces inspection of the
actual source fragment. Stored and fresh identities have the same evidence
contract, but a stored chunk is never reconstructed as a complete document.
"""
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import urlsplit

from .contracts import PUBLIC_RESEARCH_ID, PublicProvenance
from .context_policy import validate_groups
from .learning_contracts import Evidence
from .research import DOCUMENT_TYPES, public_url
from .research_protocol import post_json


@dataclass(frozen=True)
class IndexedFragment:
    evidence: Evidence
    text: str
    provenance: PublicProvenance

    @property
    def truncated(self):
        return self.provenance.truncated

    def reference(self):
        return {"kind": "public_reference", "repository_id": PUBLIC_RESEARCH_ID,
                **self.evidence.model_dump(exclude_none=True),
                "retrieved_at": self.provenance.retrieved_at, "text": self.text}


def indexed_fragment(row):
    """Only exact, licensed, public fragments from the trusted Knowledge API."""
    if row.get("repository_id") != PUBLIC_RESEARCH_ID:
        raise ValueError("Nonpublic research fragment")
    provenance = PublicProvenance.model_validate(row.get("public_source"))
    for url in (provenance.requested_url, provenance.canonical_url):
        public_url(url)
        if urlsplit(url).query:
            raise ValueError("Public fragment URL has query parameters")
    stamp = datetime.fromisoformat(provenance.retrieved_at)
    if (stamp.utcoffset() is None or not provenance.license_note.strip()
            or provenance.content_type not in DOCUMENT_TYPES
            or row.get("source") != provenance.canonical_url
            or row.get("digest") != provenance.text_sha256):
        raise ValueError("Invalid stored public provenance")
    text = row.get("text")
    line, offset = row.get("line"), row.get("offset", 0)
    if (not isinstance(text, str) or not text.strip() or len(text) > 1800
            or type(line) is not int or type(offset) is not int):
        raise ValueError("Invalid stored public fragment")
    return IndexedFragment(Evidence(source=provenance.canonical_url, line=line,
        offset=offset, digest=provenance.text_sha256), text, provenance)


async def retrieve_public(http, query):
    data = await post_json(http, "/knowledge/context-search", {
        "repository_ids": [PUBLIC_RESEARCH_ID], "query": query, "limit": 5})
    rows = validate_groups(data, [PUBLIC_RESEARCH_ID], 5)[0]
    fragments = {}
    versions = {}
    for row in rows:
        try:
            fragment = indexed_fragment(row)
        except (ValueError, TypeError, UnicodeError):
            # Invalid public metadata is not valid evidence. Never synthesize
            # identity from a result's URL, title or text.
            continue
        digest = versions.setdefault(fragment.evidence.source, fragment.evidence.digest)
        if digest != fragment.evidence.digest:
            raise ValueError("Mixed indexed source generations")
        previous = fragments.get(fragment.evidence.identity())
        if previous is not None and previous != fragment:
            raise ValueError("Conflicting indexed fragment identity")
        fragments[fragment.evidence.identity()] = fragment
    return list(fragments.values())
