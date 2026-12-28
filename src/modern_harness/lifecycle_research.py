"""Public research from host-curated URLs and topic IDs, never agent-supplied queries."""
from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
import tempfile
import time
from urllib.parse import urlsplit, unquote

import httpx
from .credentials import load_key
from .research import PublicDocument, MAX_BODY, public_url
from .research_cli import ingest


def _save(path, value):
    fd, filename = tempfile.mkstemp(prefix=".research-", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as stream:
            json.dump(value, stream)
        os.replace(filename, path)
    finally:
        Path(filename).unlink(missing_ok=True)


def approved_policy(url, policies):
    """Match explicit HTTPS origin and exact path or slash-terminated path prefix."""
    try:
        host, _ = public_url(url)
        parsed = urlsplit(url)
        if parsed.query:
            return None
        path = unquote(parsed.path or "/")
        if "\\" in path or "%" in path or any(p in (".", "..") for p in path.split("/")):
            return None
        for rule in policies:
            allowed_host, _ = public_url(rule.url)
            prefix = unquote(urlsplit(rule.url).path or "/")
            if host == allowed_host and (path == prefix or (prefix.endswith("/") and path.startswith(prefix))):
                return rule
    except (ValueError, UnicodeError):
        pass
    return None


def broker_request(broker, endpoint, payload):
    with broker.stream("POST", endpoint, json=payload) as response:
        response.raise_for_status()
        raw = bytearray()
        for block in response.iter_bytes():
            raw.extend(block)
            if len(raw) > MAX_BODY:
                raise ValueError("Research response too large")
    return raw


def fetch_document(broker, knowledge, url, policies):
    policy = approved_policy(url, policies)
    if policy is None:
        raise ValueError("Unapproved public source")
    doc = PublicDocument.model_validate_json(broker_request(broker, "/fetch", {"url": url}))
    canonical = approved_policy(doc.canonical_url, policies)
    if doc.requested_url != url or canonical is None or canonical.license != policy.license:
        raise ValueError("Research source redirected outside its approved storage policy")
    ingest(doc, policy.license, knowledge)


def refresh(cfg, folder, *, requested_topics=None, broker_transport=None, knowledge_transport=None, clock=time.time):
    research = cfg.intelligence.lifecycle.research
    result = {"refreshed": 0, "unchanged": 0, "failed": 0, "topics": {}}
    if research is None:
        return result
    permitted = {topic.id: topic for topic in research.topics}
    if requested_topics is None:
        topics = [topic for topic in research.topics if topic.prefetch]
        sources = research.sources
    else:
        if any(topic not in permitted for topic in requested_topics):
            raise ValueError("Unapproved research topic")
        topics = [permitted[topic] for topic in sorted(set(requested_topics))]
        sources = []
    if not sources and not topics:
        return result
    load_key("HARNESS_RESEARCH_KEY")
    key = os.environ["HARNESS_RESEARCH_KEY"]
    if len(key) < 16 or key == os.environ["HARNESS_API_KEY"]:
        raise ValueError("Configure an independent research broker key")
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    state = folder / "research.json"
    previous = json.loads(state.read_text()) if state.exists() else {}

    def fingerprint(obj):
        return hashlib.sha256(json.dumps([research.broker, cfg.server.knowledge,
                                          obj.model_dump(mode="json")], sort_keys=True).encode()).hexdigest()

    def recent(pin):
        elapsed = clock() - previous.get(pin, -research.refresh_seconds)
        return 0 <= elapsed < research.refresh_seconds

    def completed(pin):
        previous[pin] = clock()
        _save(state, previous)

    with httpx.Client(base_url=research.broker, timeout=45, trust_env=False, follow_redirects=False,
                      headers={"Authorization": "Bearer " + key}, transport=broker_transport) as broker, \
         httpx.Client(base_url=cfg.server.knowledge, timeout=600, trust_env=False,
                      headers={"Authorization": "Bearer " + os.environ["HARNESS_API_KEY"]},
                      transport=knowledge_transport) as knowledge:
        for source in sources:
            pin = fingerprint(source)
            if recent(pin):
                result["unchanged"] += 1
                continue
            try:
                fetch_document(broker, knowledge, source.url, [source])
                completed(pin)
                result["refreshed"] += 1
            except (ValueError, OSError, httpx.HTTPError):
                result["failed"] += 1
        for topic in topics:
            pin = fingerprint(topic)
            if recent(pin):
                result["topics"][topic.id] = {"status": "current"}
                continue
            try:
                # The query is always the exact operator-owned literal, never
                # a model prompt, selected file, path, or agent-provided query.
                data = json.loads(broker_request(broker, "/search", {"query": topic.query}))
                if not isinstance(data.get("results"), list):
                    raise ValueError("Invalid public search response")
                seen = set()
                imported = failed = 0
                for item in data["results"][:10]:
                    url = item.get("url") if isinstance(item, dict) else None
                    if not isinstance(url, str) or url in seen or approved_policy(url, topic.allowed) is None:
                        continue
                    seen.add(url)
                    try:
                        fetch_document(broker, knowledge, url, topic.allowed)
                        imported += 1
                        result["refreshed"] += 1
                    except (ValueError, OSError, httpx.HTTPError):
                        failed += 1
                        result["failed"] += 1
                    if len(seen) >= topic.max_documents:
                        break
                result["topics"][topic.id] = {"status": "partial" if failed else "completed",
                                               "imported": imported, "failed": failed}
                if not failed:
                    completed(pin)
            except (ValueError, OSError, httpx.HTTPError, AttributeError):
                result["topics"][topic.id] = {"status": "failed"}
                result["failed"] += 1
    return result



def collect_live_documents(http, session_url, admin, token, policy):
    """Bounded export only to the independently authenticated host."""
    raw = bytearray()
    with http.stream("GET", session_url + "/live-documents", headers={
            "Authorization": "Bearer " + admin, "X-Harness-Session": token}) as response:
        response.raise_for_status()
        for block in response.iter_bytes():
            raw.extend(block)
            if len(raw) > 4 * MAX_BODY:
                raise ValueError("Live research export exceeds byte budget")
    from .research_analysis import ResearchExport
    export = ResearchExport.model_validate_json(raw)
    if (len(export.documents) > policy.max_attempts_per_session * policy.max_documents
            or len(export.findings) > (policy.analysis.max_claims * policy.max_attempts_per_session
                                      if policy.analysis else policy.deep.max_claims_per_topic * policy.max_attempts_per_session
                                      if policy.deep else 0)):
        raise ValueError("Invalid live research export budget")
    return export


@dataclass
class ResearchRetention:
    counts: dict[str, int] = field(default_factory=dict)
    candidate_ids: set[int] = field(default_factory=set)


def retain_live_documents(cfg, export, policies, *, transport=None):
    """Import eligible documents, then propose claims with ALL evidence retained."""
    from .research_protocol import checked_document
    from .knowledge_client import request
    retention = ResearchRetention(counts={"retained": 0, "retention_failures": 0})
    result = retention.counts
    retained = set()
    # Existing public evidence is not silently re-imported. Current operator
    # retention policy and the candidate service's exact evidence check apply.
    indexed = {e.identity() for e in export.indexed_evidence
               if approved_policy(e.source, policies) is not None}
    with httpx.Client(base_url=cfg.server.knowledge, timeout=600, trust_env=False,
                      follow_redirects=False, headers={"Authorization": "Bearer " + os.environ["HARNESS_API_KEY"]},
                      transport=transport) as knowledge:
        for doc in export.documents:
            try:
                checked_document(doc)
                requested = approved_policy(doc.requested_url, policies)
                canonical = approved_policy(doc.canonical_url, policies)
                if requested is None or canonical is None or requested != canonical:
                    continue
                ingest(doc, canonical.license, knowledge)
                retained.add((doc.canonical_url, doc.text_sha256))
                result["retained"] += 1
            except (ValueError, OSError, httpx.HTTPError):
                result["retention_failures"] += 1
        if export.findings:
            result.update(retained_findings=0, finding_retention_failures=0)
        for finding in export.findings:
            # Do not silently drop a disallowed or failed opposing source.
            if not all((e.source, e.digest) in retained or e.identity() in indexed for e in finding.evidence):
                continue
            try:
                response = request(knowledge, "POST", "/learning/candidates",
                                   json=finding.model_dump(mode="json", exclude_none=True))
                identifier = response.get("id") if isinstance(response, dict) else None
                if type(identifier) is not int or identifier <= 0:
                    raise ValueError("Invalid candidate identifier")
                retention.candidate_ids.add(identifier)
                result["retained_findings"] += 1
            except (ValueError, OSError, httpx.HTTPError):
                result["finding_retention_failures"] += 1
    return retention
