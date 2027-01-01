"""Canonical deployment inventory and pure, host-relative service graph."""
from dataclasses import dataclass
import os
from pathlib import Path
import re
import socket
import tomllib
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, field_validator, model_validator
from .worker_config import Agent, Intelligence, WorkspaceConfig, WorkerConfig, Strict, SemanticNavigation
from .network_bind import bind_selector, loopback_selector, resolve_ipv4, local_ipv4_addresses, require_local_ipv4, private_ipv4
from .session_memory import SessionMemorySpec
from .embedding_cache import validate_cache_setting
from .tool_contracts import FunesDeclaration, SerenaDeclaration
from .context_limits import (MAX_CONTEXT_TOKENS, DEFAULT_INFERENCE_TIMEOUT, MAX_INFERENCE_TIMEOUT,
                             DEFAULT_REQUEST_BYTES, MAX_REQUEST_BYTES, validate_context)


@dataclass(frozen=True)
class Definition:
    runtime: str
    container: str
    port: int = 0
    published_port: int = 0
    deps: tuple[str, ...] = ()
    publish: bool = False
    volume: str = ""
    health: str = "/health"
    group: str = "core"


# Logical names are stable. Container/volume names for the existing stack
# intentionally match the original Compose project to preserve data/ownership.
SERVICES = {
    "inference": Definition("systemd", "strata", 8080),
    "vision": Definition("external", "vision", 8090),
    "embedding": Definition("systemd", "embedding", 8081),
    "qdrant": Definition("compose", "qdrant", 6333, volume="qdrant", health="/healthz"),
    "knowledge": Definition("compose", "knowledge", 8001, deps=("qdrant", "embedding"), publish=True, volume="knowledge"),
    "routing": Definition("compose", "gateway", 4000, 4001, deps=("inference", "embedding"), health="/health/liveliness"),
    "gateway": Definition("compose", "intelligence_gateway", 4000, deps=("routing", "knowledge"), publish=True),
    "node": Definition("systemd", "node-exporter", 9100, health="/metrics"),
    "gpu": Definition("systemd", "gpu-exporter", 9835, health="/metrics"),
    "searxng": Definition("compose", "searxng", 8080, 8888, volume="searxng", health="/", group="research"),
    "research": Definition("compose", "public-research", 8002, deps=("searxng",), publish=True, group="research"),
    "prometheus": Definition("compose", "prometheus", 9090, publish=True, volume="prometheus", health="/-/ready"),
    "grafana": Definition("compose", "grafana", 3000, deps=("prometheus",), publish=True, volume="grafana", health="/api/health"),
    "webui": Definition("compose", "webui", 8080, 3001, deps=("gateway",), publish=True, volume="webui", health="/health"),
    "phoenix": Definition("compose", "phoenix", 6006, publish=True, volume="phoenix", health="/"),
    "agent": Definition("foreground", "agent", deps=("gateway", "knowledge")),
}
VOLUME_TARGETS = {"qdrant": "/qdrant/storage", "knowledge": "/data", "prometheus": "/prometheus",
                  "grafana": "/var/lib/grafana", "webui": "/app/backend/data", "phoenix": "/data",
                  "searxng": "/var/cache/searxng"}
CORE = ("inference", "embedding", "qdrant", "knowledge", "routing", "gateway")
METRICS = {"inference": "/metrics", "node": "/metrics", "gpu": "/metrics",
           "knowledge": "/metrics/", "gateway": "/metrics/"}
_ID = re.compile(r"[a-z][a-z0-9_-]{0,62}")
_ALIAS = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}")
_HOST = re.compile(r"[a-zA-Z0-9](?:[a-zA-Z0-9.-]{0,251}[a-zA-Z0-9])?")


def config_dir():
    return Path.home() / ".config/modern-harness"


def default_path():
    return config_dir() / "harness.toml"


def clean_path(value):
    if not isinstance(value, str) or not Path(value).expanduser().is_absolute() or "\0" in value or "$" in value:
        raise ValueError("Expected an absolute local path (or ~/...) without interpolation")
    return value


def remote_address(value):
    if not _HOST.fullmatch(value) or ".." in value:
        raise ValueError("Host address must be a DNS name or IPv4 address")
    return value


def endpoint(value):
    parsed = urlsplit(value)
    if (parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password
            or parsed.query or parsed.fragment or "$" in value or any(c.isspace() for c in value)):
        raise ValueError("Use an explicit HTTP(S) service root URL, without credentials or query")
    _ = parsed.port
    if parsed.path.rstrip("/").endswith("/v1"):
        raise ValueError("Configure the service root URL without /v1; the API suffix is derived")
    return value.rstrip("/")


class Host(Strict):
    address: str
    bind: str | None = None  # defaults to the advertised address
    source: str | None = None  # optional local Harness checkout for explicit build/render
    docker_socket: str = "/var/run/docker.sock"
    docker_sudo: bool = Field(default=False, strict=True)  # local Docker access only

    _address = field_validator("address")(remote_address)
    @field_validator("bind")
    @classmethod
    def validate_bind(cls, value):
        return bind_selector(value) if value is not None else None

    @field_validator("source", "docker_socket")
    @classmethod
    def paths(cls, value):
        return clean_path(value) if value is not None else None


class Placement(Strict):
    host: str
    runtime: Literal["compose", "systemd", "external", "foreground"] | None = None
    port: int | None = Field(default=None, ge=1024, le=65535)
    bind: str | None = None
    url: str | None = None
    volume: str | None = None
    existing_volume: bool = False

    @field_validator("bind")
    @classmethod
    def bind_is_private(cls, value):
        return bind_selector(value) if value is not None else None

    @field_validator("url")
    @classmethod
    def clean_url(cls, value):
        return endpoint(value) if value is not None else None

    @field_validator("volume")
    @classmethod
    def safe_volume(cls, value):
        if value is not None and not _ALIAS.fullmatch(value):
            raise ValueError("Invalid Docker volume name")
        return value


class Deployment(Strict):
    project: str = "modern_harness"
    default_host: str | None = None
    # Explicit acknowledgement that inter-host plaintext traffic is on a
    # separately protected private network/VPN. Does not configure a firewall.
    private_network: bool = False
    # Research broker requires independently enforced egress restrictions.
    research_egress: bool = False

    @field_validator("project")
    @classmethod
    def project_id(cls, value):
        if not _ID.fullmatch(value) or len(value) > 48:
            raise ValueError("Use a lowercase Compose project name (max 48 characters)")
        return value


class InferenceSettings(Strict):
    backend: Literal["strata", "openai"] = "strata"
    executable: str = "strata"
    profile: str = "coding-fast"
    model_id: str = "strata"
    startup_timeout: int = Field(default=300, ge=1, le=1800)
    # Owner declaration for the loaded profile, not a measured native limit.
    context_limit: int | None = Field(default=None, ge=1024, le=MAX_CONTEXT_TOKENS)
    request_timeout_seconds: int = Field(default=DEFAULT_INFERENCE_TIMEOUT, ge=30, le=MAX_INFERENCE_TIMEOUT)
    metrics_path: str = "/metrics"
    metrics_auth: bool = True
    allow_wildcard_listener: bool = False

    @field_validator("metrics_path")
    @classmethod
    def metrics(cls, value):
        if not re.fullmatch(r"/[a-zA-Z0-9/_-]*", value):
            raise ValueError("Metrics path must be a local absolute HTTP path")
        return value


class VisionSettings(Strict):
    """Explicit independent owner-managed local vision service, never installed here."""
    alias: str = "vision"
    model_id: str

    @model_validator(mode="after")
    def safe(self):
        if (not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}",self.alias) or self.alias == "embedding"
                or not self.model_id.strip() or len(self.model_id)>200 or "$" in self.model_id
                or any(ord(c)<32 for c in self.model_id)):
            raise ValueError("Invalid vision alias or model ID")
        return self


class EmbeddingSettings(Strict):
    cache_dir: str | None = None  # local to the embedding owner
    _cache = field_validator("cache_dir")(validate_cache_setting)
    model: str = "intfloat/multilingual-e5-large"
    dimension: int = Field(default=1024, ge=1, le=65536)
    threads: int = Field(default=2, ge=1, le=128)
    startup_timeout: int = Field(default=60, ge=1, le=1800)


class TokenizerArtifact(Strict):
    path: str
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    _path = field_validator("path")(clean_path)


class GatewaySettings(Strict):
    model: str = "coding"
    intelligence: bool = True
    # Coding aliases use the selected inference API. The optional separately
    # enrolled vision service has one distinct alias, no failover or replicas.
    aliases: dict[str, str] = Field(default_factory=dict, max_length=32)
    request_limit_bytes: int = Field(default=DEFAULT_REQUEST_BYTES, ge=1024*1024, le=MAX_REQUEST_BYTES)
    tokenizers: dict[str, TokenizerArtifact] = Field(default_factory=dict, max_length=32)


class ExporterSettings(Strict):
    executable: str
    args: list[str] = Field(default_factory=list)


class QdrantSettings(Strict):
    # A separated managed database must use TLS + a dedicated API key.
    tls_cert: str | None = None
    tls_key: str | None = None
    ca_cert: str | None = None  # knowledge host; optional custom CA trust

    @field_validator("tls_cert", "tls_key", "ca_cert")
    @classmethod
    def paths(cls, value):
        return clean_path(value) if value is not None else None

    @model_validator(mode="after")
    def pair(self):
        if bool(self.tls_cert) != bool(self.tls_key):
            raise ValueError("Configure both Qdrant TLS certificate and private key")
        return self


class PrometheusSettings(Strict):
    scrape_interval: str = "10s"
    retention: str = "15d"

    @field_validator("scrape_interval", "retention")
    @classmethod
    def duration(cls, value):
        if not re.fullmatch(r"[1-9][0-9]*(?:s|m|h|d|w)", value):
            raise ValueError("Use a positive Prometheus duration")
        return value


class DeploymentIntelligence(Intelligence):
    # Desired install declarations are topology-only; WorkerConfig sees only
    # resolved, installed runtime contracts.
    session_memory: FunesDeclaration | SessionMemorySpec | None = None
    semantic_navigation: SerenaDeclaration | SemanticNavigation | None = None


class Topology(Strict):
    deployment: Deployment = Field(default_factory=Deployment)
    hosts: dict[str, Host] = Field(min_length=1, max_length=32)
    placement: dict[str, Placement] = Field(default_factory=dict)
    inference: InferenceSettings = Field(default_factory=InferenceSettings)
    vision: VisionSettings | None = None
    embedding: EmbeddingSettings = Field(default_factory=EmbeddingSettings)
    gateway: GatewaySettings = Field(default_factory=GatewaySettings)
    qdrant: QdrantSettings = Field(default_factory=QdrantSettings)
    prometheus: PrometheusSettings = Field(default_factory=PrometheusSettings)
    node: ExporterSettings = Field(default_factory=lambda: ExporterSettings(executable="node_exporter"))
    gpu: ExporterSettings = Field(default_factory=lambda: ExporterSettings(executable="nvidia_gpu_exporter"))
    agent: Agent = Field(default_factory=Agent)
    intelligence: DeploymentIntelligence = Field(default_factory=DeploymentIntelligence)
    workspaces: dict[str, WorkspaceConfig] = Field(default_factory=dict)

    @field_validator("placement", mode="before")
    @classmethod
    def short_placements(cls, value):
        if not isinstance(value, dict):
            return value
        return {name: {"host": entry} if isinstance(entry, str) else entry for name, entry in value.items()}

    @model_validator(mode="after")
    def validate_topology(self):
        if any(not _ID.fullmatch(name) for name in self.hosts):
            raise ValueError("Host identifiers must be lowercase logical names")
        if self.deployment.default_host:
            if self.deployment.default_host not in self.hosts:
                raise ValueError("Unknown default_host")
            for name in (*CORE, "agent"):
                self.placement.setdefault(name, Placement(host=self.deployment.default_host))
        for name, p in self.placement.items():
            if name not in SERVICES or p.host not in self.hosts:
                raise ValueError(f"Unknown service or host in placement: {name}")
            spec = SERVICES[name]
            runtime = self.runtime(name)
            if runtime not in {spec.runtime, "external"} or (name == "agent" and runtime != "foreground"):
                raise ValueError(f"Unsupported runtime for {name}: {runtime}")
            if runtime == "external":
                if not p.url or p.port or p.bind or p.volume or p.existing_volume:
                    raise ValueError(f"External {name} requires URL only (no managed bind or volume)")
            elif p.url:
                raise ValueError(f"Managed {name} derives its URL; do not specify url")
            if runtime == "foreground" and (p.port or p.bind or p.volume or p.existing_volume):
                raise ValueError("Foreground agent has no generic service port; use agent.lan")
            if (p.volume or p.existing_volume) and not spec.volume:
                raise ValueError(f"{name} has no managed persistent volume")
        if "gateway" not in self.placement or "knowledge" not in self.placement:
            raise ValueError("The gateway and knowledge service must be placed")
        for name in self.placement:
            for need in self.dependencies(name):
                if need not in self.placement:
                    raise ValueError(f"{name} requires placement of {need}")
        if "agent" not in self.placement and any(
                isinstance(tool, (FunesDeclaration, SerenaDeclaration)) and tool.enabled
                for tool in (self.intelligence.session_memory, self.intelligence.semantic_navigation)):
            raise ValueError("Managed Intelligence tools require an agent placement")
        if "inference" in self.placement and self.runtime("inference") == "systemd" and self.inference.backend != "strata":
            raise ValueError("Managed inference is Strata; other engines use external runtime")
        coding=self.coding_aliases()
        if (self.vision is not None)!=("vision" in self.placement):
            raise ValueError("Configure both [vision] and [placement.vision] for an independent vision service")
        if self.vision:
            p=self.placement["vision"]
            parsed=urlsplit(p.url)
            # Pin the additional service to an owner-selected private IPv4,
            # not a DNS/public/cloud destination or requester-controlled URL.
            private_ipv4(parsed.hostname, allow_loopback=False)
            if parsed.path or (parsed.scheme=="http" and not self.deployment.private_network):
                raise ValueError("Vision requires a private root HTTP(S) endpoint and acknowledged private network for HTTP")
            if self.vision.alias in coding or self.gateway.model==self.vision.alias:
                raise ValueError("Independent vision alias must be distinct from coding aliases")
            if not self.gateway.intelligence or "routing" not in self.placement or self.runtime("routing")!="compose":
                raise ValueError("Independent vision requires managed routing and Intelligence Gateway")
        aliases = self.aliases()
        if (self.gateway.model not in coding or any(not _ALIAS.fullmatch(a) or a == "embedding" or
                not isinstance(model, str) or not model.strip() or len(model) > 200 or "$" in model
                for a, model in aliases.items())):
            raise ValueError("Invalid local coding alias mapping or selected gateway.model")
        validate_context(self.agent.context, self.agent.output, self.inference.context_limit)
        if not set(self.gateway.tokenizers) <= set(aliases):
            raise ValueError("Tokenizer artifacts must name declared gateway aliases")
        if self.runtime("gateway") == "external" and self.gateway.intelligence:
            # External may be another Modern Harness; its session contract is
            # operator responsibility. Do not silently downgrade.
            pass
        if "research" in self.placement and self.runtime("research") == "compose" and not self.deployment.research_egress:
            raise ValueError("Managed research requires deployment.research_egress=true and an independently restricted egress network")
        if "searxng" in self.placement and self.runtime("searxng") == "compose":
            if "research" not in self.placement or self.runtime("research") != "compose":
                raise ValueError("Managed SearXNG requires a managed research broker")
        if self.intelligence.lifecycle.research:
            if "research" not in self.placement:
                raise ValueError("Lifecycle research requires a placed research broker")
            supplied = self.intelligence.lifecycle.research
            if supplied.live and (not self.intelligence.lifecycle.enabled or not self.gateway.intelligence):
                raise ValueError("Live research requires the enabled lifecycle and intelligence gateway")
            if supplied.live and supplied.live.deep:
                deep = supplied.live.deep
                qualified = set(deep.model_aliases) | ({deep.visual.model_alias} if deep.visual else set())
                if not qualified <= set(aliases):
                    raise ValueError("Deep research model aliases must exist in the declared local gateway routes")
            if "broker" in supplied.model_fields_set and supplied.broker != self.url("research"):
                raise ValueError("Configure research broker URL only via placement.research")
        if "knowledge" in self.placement and self.runtime("knowledge") == "compose" and "qdrant" in self.placement:
            if self.qdrant_remote():
                if self.runtime("qdrant") == "compose" and not self.qdrant.tls_cert:
                    raise ValueError("Separated managed Qdrant requires TLS certificate/key and dedicated QDRANT_API_KEY")
                if not self.url("qdrant", "knowledge").startswith("https://"):
                    raise ValueError("Separated Qdrant requires HTTPS and dedicated QDRANT_API_KEY")
        if self.qdrant.tls_cert and ("qdrant" not in self.placement or self.runtime("qdrant") != "compose"):
            raise ValueError("Qdrant server TLS files apply only to managed Qdrant")
        if self.qdrant.tls_cert and not self.qdrant_remote():
            raise ValueError("Keep colocated Qdrant private on the Compose network; TLS is for separated Qdrant")
        # No implicit LAN exposure and no port collisions for actual host listeners.
        ports = {}
        volumes = set()
        for name, p in self.placement.items():
            if self.runtime(name) in ("foreground", "external"):
                continue
            if self.listener(name):
                key = (p.host, self.port(name))
                if key in ports:
                    raise ValueError(f"Host port collision: {ports[key]} and {name} on {p.host}:{key[1]}")
                ports[key] = name
            if self.volume(name):
                key = (p.host, self.volume(name))
                if key in volumes:
                    raise ValueError(f"Duplicate persistent volume on {p.host}: {key[1]}")
                volumes.add(key)
            if self.listener(name) and not loopback_selector(self.bind(name)) and not self.tls(name) and not self.deployment.private_network:
                raise ValueError(f"{name} uses private-network HTTP; explicitly acknowledge deployment.private_network")
            if self.needs_lan(name):
                if loopback_selector(self.bind(name)):
                    raise ValueError(f"{name} needs a non-loopback private bind on {p.host}")
                if not self.tls(name) and not self.deployment.private_network:
                    raise ValueError(f"{name} uses private-network HTTP; explicitly acknowledge deployment.private_network")
                if loopback_selector(self.hosts[p.host].address):
                    raise ValueError(f"{p.host} needs a reachable advertised address")
        if self.agent.lan and "agent" in self.placement:
            key = (self.placement["agent"].host, self.agent.lan.port)
            if key in ports:
                raise ValueError("Agent LAN port collides with a placed service")
        self.order()
        return self

    def runtime(self, name):
        p = self.placement[name]
        # Preserve older SearXNG declarations that supplied a URL without an
        # explicit runtime. An owned engine derives its endpoint like all others.
        if name == "searxng" and p.runtime is None and p.url:
            return "external"
        return p.runtime or SERVICES[name].runtime

    def dependencies(self, name):
        if self.runtime(name) == "external":
            return ()
        if name == "routing" and self.vision:
            return (*SERVICES[name].deps,"vision")
        if name == "agent" and self.intelligence.lifecycle.research:
            return (*SERVICES[name].deps, "research")
        if name == "gateway" and self.intelligence.lifecycle.research and self.intelligence.lifecycle.research.live:
            return (*SERVICES[name].deps, "research")
        return SERVICES[name].deps

    def consumers(self, name):
        result = [n for n in self.placement if name in self.dependencies(n)]
        if name in METRICS and "prometheus" in self.placement and self.runtime("prometheus") == "compose":
            result.append("prometheus")
        return result

    def same_network(self, name, consumer):
        return (self.runtime(name) == self.runtime(consumer) == "compose" and
                self.placement[name].host == self.placement[consumer].host and
                SERVICES[name].group == SERVICES[consumer].group)

    def needs_lan(self, name):
        return any(
            self.placement[name].host != self.placement[n].host or
            # A sandbox cannot use the host's loopback. A container cannot use
            # the host's loopback either; use an explicit privately bound route.
            n == "agent" or (self.runtime(n) == "compose" and not self.same_network(name, n))
            for n in self.consumers(name)
        )

    def published(self, name):
        if self.runtime(name) != "compose":
            return False
        return (SERVICES[name].publish or self.needs_lan(name)
                or any(not self.same_network(name, n) for n in self.consumers(name)))

    def listener(self, name):
        return self.runtime(name) == "systemd" or self.published(name)

    def port(self, name):
        d = SERVICES[name]
        return self.placement[name].port or d.published_port or d.port

    def bind(self, name):
        p = self.placement[name]
        owner = self.hosts[p.host]
        return bind_selector(p.bind or owner.bind or owner.address)

    def tls(self, name):
        return name == "qdrant" and bool(self.qdrant.tls_cert)

    def url(self, name, consumer=None):
        p = self.placement[name]
        if self.runtime(name) == "external":
            return p.url
        if self.runtime(name) == "foreground":
            raise ValueError("The agent is a foreground session, not a service URL")
        scheme = "https" if self.tls(name) else "http"
        if consumer and self.same_network(name, consumer) and not self.tls(name):
            return f"http://{SERVICES[name].container}:{SERVICES[name].port}"
        address = self.bind(name) if loopback_selector(self.bind(name)) else self.hosts[p.host].address
        return f"{scheme}://{address}:{self.port(name)}"

    def qdrant_remote(self):
        return ("qdrant" in self.placement and "knowledge" in self.placement and
                not self.same_network("qdrant", "knowledge"))

    def coding_aliases(self):
        return self.gateway.aliases or {"coding": self.inference.model_id}

    def aliases(self):
        result=dict(self.coding_aliases())
        if self.vision:
            result[self.vision.alias]=self.vision.model_id
        return result

    def volume(self, name):
        spec, p = SERVICES[name], self.placement[name]
        if self.runtime(name) != "compose" or not spec.volume:
            return None
        return p.volume or f"{self.deployment.project}_{spec.volume}"

    def order(self):
        ordered, active = [], set()
        def visit(name):
            if name in ordered:
                return
            if name in active:
                raise ValueError("Cyclic service dependencies")
            active.add(name)
            for dep in self.dependencies(name):
                visit(dep)
            active.remove(name)
            ordered.append(name)
        for name in SERVICES:
            if name in self.placement:
                visit(name)
        return ordered

    def worker_config(self, host, *, resolve_tools=True, skip_tools=(), bindings=None):
        """In-memory projection consumed by existing narrow native/agent code."""
        if host not in self.hosts:
            raise ValueError(f"Unknown local host: {host}")
        local = [SERVICES[n].container for n in self.order()
                 if self.placement[n].host == host and self.runtime(n) == "systemd"]
        bindings = bindings or {}
        def native_url(name):
            # Host-side health probes use the same pinned IP as the listener.
            return f"http://{bindings[name]}:{self.port(name)}" if name in bindings else self.url(name)
        inf = self.inference.model_dump(exclude={"metrics_path", "metrics_auth", "allow_wildcard_listener"})
        inf.update(url=native_url("inference") if "inference" in self.placement else "http://127.0.0.1:8080")
        emb = self.embedding.model_dump()
        emb.update(enabled="embedding" in self.placement)
        if "embedding" in self.placement:
            emb.update(port=self.port("embedding"), endpoint=native_url("embedding"))
            if self.runtime("embedding") == "systemd":
                emb["bind"] = bindings.get("embedding") or self.bind("embedding")
        monitoring = {}
        for n in ("node", "gpu"):
            spec = getattr(self, n)
            args = list(spec.args)
            if n in self.placement and self.runtime(n) == "systemd":
                if any(arg.startswith("--web.listen-address") for arg in args):
                    raise ValueError(f"Configure {n} listener via placement, not exporter args")
                args.insert(0, f"--web.listen-address={bindings.get(n) or self.bind(n)}:{self.port(n)}")
            monitoring[n] = {"executable": spec.executable, "args": args, "enabled": n in self.placement,
                             "url": native_url(n) if n in self.placement else f"http://127.0.0.1:{SERVICES[n].port}"}
        intel = self.intelligence.model_dump(mode="json")
        from .managed_tools import ManagedTools, TYPES
        tools = ManagedTools(self, host).resolve(skip=skip_tools) if resolve_tools else {name: None for name in TYPES}
        intel.update({name: spec.model_dump(mode="json") if spec else None for name, spec in tools.items()})
        if self.intelligence.lifecycle.research:
            intel["lifecycle"]["research"]["broker"] = self.url("research", "agent") if "agent" in self.placement else self.url("research")
        return WorkerConfig.model_validate({
            "server": {"gateway": self.url("gateway", "agent" if "agent" in self.placement else None) + "/v1",
                       "knowledge": self.url("knowledge", "agent" if "agent" in self.placement else None),
                       "model": self.gateway.model, "intelligence": self.gateway.intelligence},
            "inference": inf, "embedding": emb, "monitoring": monitoring,
            "agent": self.agent.model_dump(mode="json"), "intelligence": intel,
            "workspaces": {k: v.model_dump(mode="json") for k, v in self.workspaces.items()},
            "local_services": local, "deployment_host": host,
            "privileged_socket": str(Path(self.hosts[host].docker_socket).expanduser())})

    def describe(self, host=None):
        if host is not None and host not in self.hosts:
            raise ValueError(f"Unknown host: {host}")
        from .managed_tools import declarations
        return {"project": self.deployment.project, "intelligence_tools": [tool for tool in declarations(self) if host is None or tool["host"] == host], "services": [
            {"service": n, "host": self.placement[n].host, "runtime": self.runtime(n),
             "endpoint": self.url(n) if n != "agent" and (self.runtime(n) != "compose" or self.published(n)) else None,
             "published": self.published(n), "bind": self.bind(n) if self.listener(n) else None, "volume": self.volume(n),
             "dependencies": [{"service": d, "url": self.url(d, n)} for d in self.dependencies(n)]}
            for n in self.order() if host is None or self.placement[n].host == host]}


def resolve_local_bindings(topology, host, names=None, *, verify_local=True):
    """Resolve only this owner's actual listeners; never resolve other hosts.

    Rendering is inspect-only and may use offline numeric fixture addresses.
    Apply/start must verify every resolved address against local interfaces.
    """
    if host not in topology.hosts:
        raise ValueError(f"Unknown local host: {host}")
    selected = [n for n in (topology.order() if names is None else names)
                if topology.placement[n].host == host and topology.listener(n)]
    interfaces = local_ipv4_addresses() if selected and verify_local else None
    cache, result = {}, {}
    for n in selected:
        selector = topology.bind(n)
        if selector not in cache:
            address = resolve_ipv4(selector)
            if verify_local:
                require_local_ipv4(address, interfaces)
            cache[selector] = address
        result[n] = cache[selector]
    return result


def load_topology(path=None):
    path = Path(path or os.getenv("HARNESS_CONFIG", str(default_path()))).expanduser().resolve()
    if not path.is_file():
        raise ValueError(f"Topology not found: {path}; use deployments/harness.example.toml or deploy migrate-worker")
    with path.open("rb") as file:
        data = tomllib.load(file)
    if "server" in data:
        raise ValueError("Legacy worker.toml is migration input only; run harness deploy migrate-worker")
    return Topology.model_validate(data), path


def local_host(topology, explicit=None):
    # The explicit host is the host this command is executing ON, not a remote
    # target. No DNS queries or automatic SSH are performed.
    selected = explicit or os.getenv("HARNESS_HOST")
    if not selected:
        pin = config_dir() / "host-id"
        if pin.exists():
            selected = pin.read_text().strip()
    if not selected:
        hostname = socket.gethostname().casefold()
        matches = [name for name, h in topology.hosts.items() if hostname in (name.casefold(), h.address.casefold())]
        if len(matches) == 1:
            selected = matches[0]
        elif len(topology.hosts) == 1:
            selected = next(iter(topology.hosts))
    if selected not in topology.hosts:
        raise ValueError("Select the executing host once with harness deploy use-host NAME or HARNESS_HOST")
    return selected
