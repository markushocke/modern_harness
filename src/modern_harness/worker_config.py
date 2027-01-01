"""Validated, host-owned worker configuration. No model or secret download here."""
import os
import ipaddress
import re
from pathlib import Path
import tomllib
from urllib.parse import urlsplit
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from .lifecycle_config import Lifecycle
from .embedding_cache import validate_cache_setting
from .network_bind import PRIVATE_NETWORKS, bind_selector, resolve_ipv4
from .context_limits import (MAX_CONTEXT_TOKENS, DEFAULT_INFERENCE_TIMEOUT, MAX_INFERENCE_TIMEOUT,
                             validate_context)


def default_config() -> Path:
    return Path.home() / ".config/modern-harness/harness.toml"


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


def server_urls(host):
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*", host):
        raise ValueError("HARNESS_SERVER_HOST/server.host must be a DNS name or IPv4 address")
    return f"http://{host}:4000/v1", f"http://{host}:8001"


class Server(Strict):
    host: str | None = None
    gateway: str
    knowledge: str
    model: str = "coding"
    intelligence: bool = False # host registers a scoped gateway credential

    @model_validator(mode="before")
    @classmethod
    def resolve_host(cls, value):
        if not isinstance(value, dict):
            return value
        value = dict(value)
        host = os.getenv("HARNESS_SERVER_HOST") or value.get("host")
        if host and ("gateway" not in value or "knowledge" not in value):
            gateway, knowledge = server_urls(host)
            value.setdefault("gateway", gateway)
            value.setdefault("knowledge", knowledge)
        return value

    @model_validator(mode="after")
    def scoped_url(self):
        if self.intelligence and not self.gateway.endswith("/v1"):
            raise ValueError("Intelligence gateway URL must end in /v1")
        return self

    @field_validator("gateway", "knowledge")
    @classmethod
    def clean_url(cls, value):
        url = urlsplit(value)
        if url.scheme not in ("http", "https") or not url.hostname or url.username or url.password or url.query or url.fragment:
            raise ValueError("Use a trusted HTTP(S) URL without credentials, query or fragment")
        return value.rstrip("/")


class Inference(Strict):
    backend: str = "strata"
    executable: str = "strata"
    profile: str = "coding-fast"
    model_id: str = "strata"
    url: str = "http://127.0.0.1:8080"
    startup_timeout: int = Field(default=300, ge=1, le=1800)
    context_limit: int | None = Field(default=None, ge=1024, le=MAX_CONTEXT_TOKENS)
    request_timeout_seconds: int = Field(default=DEFAULT_INFERENCE_TIMEOUT, ge=30, le=MAX_INFERENCE_TIMEOUT)

    @field_validator("backend")
    @classmethod
    def only_strata(cls, value):
        if value not in ("strata", "openai"):
            raise ValueError("Use Strata or an externally managed OpenAI-compatible inference API")
        return value

    @field_validator("url")
    @classmethod
    def url_is_http(cls, value):
        return Server.clean_url(value)


class Embedding(Strict):
    enabled: bool = True
    bind: str = "127.0.0.1"
    port: int = Field(default=8081, ge=1024, le=65535)
    model: str = "intfloat/multilingual-e5-large"
    dimension: int = Field(default=1024, ge=1, le=65536)
    threads: int = Field(default=2, ge=1, le=128)
    startup_timeout: int = Field(default=60, ge=1, le=1800)
    endpoint: str | None = None  # derived remote endpoint in runtime projection
    cache_dir: str | None = None

    _cache = field_validator("cache_dir")(validate_cache_setting)

    @field_validator("endpoint")
    @classmethod
    def clean_endpoint(cls, value):
        return Server.clean_url(value) if value is not None else None

    @property
    def url(self):
        if self.endpoint:
            return self.endpoint
        host = "127.0.0.1" if self.bind == "0.0.0.0" else self.bind
        if ":" in host:
            host = "[" + ("::1" if host == "::" else host) + "]"
        return f"http://{host}:{self.port}"


class Exporter(Strict):
    enabled: bool = False
    executable: str
    args: list[str] = Field(default_factory=list)
    url: str

    @field_validator("url")
    @classmethod
    def url_is_http(cls, value):
        return Server.clean_url(value)


class Monitoring(Strict):
    node: Exporter = Field(default_factory=lambda: Exporter(executable="node_exporter", url="http://127.0.0.1:9100"))
    gpu: Exporter = Field(default_factory=lambda: Exporter(executable="nvidia_gpu_exporter", url="http://127.0.0.1:9835"))


# Restrict the initial LAN adapter to explicitly chosen RFC1918 IPv4 networks.
_PRIVATE_LAN = PRIVATE_NETWORKS


class AgentLan(Strict):
    bind: str
    allow_from: str
    port: int = Field(default=4096, ge=1024, le=65535)
    allow_http: bool = False
    tls_cert: str | None = None
    tls_key: str | None = None

    def _checked_ip(self, value):
        address = ipaddress.IPv4Address(value)
        network = ipaddress.IPv4Network(self.allow_from)
        if address not in network or address in (network.network_address, network.broadcast_address):
            raise ValueError("LAN bind must be a specific private IPv4 host address in allow_from")
        return str(address)

    @model_validator(mode="after")
    def validate_lan(self):
        network = ipaddress.IPv4Network(self.allow_from)
        if not any(network.subnet_of(private) for private in _PRIVATE_LAN):
            raise ValueError("LAN allow_from must be an RFC1918 IPv4 CIDR")
        selector = bind_selector(self.bind)
        try:
            address = ipaddress.IPv4Address(selector)
        except ipaddress.AddressValueError:
            # DNS is resolved only on explicit LAN startup, not config loading.
            pass
        else:
            self._checked_ip(address)
        if bool(self.tls_cert) != bool(self.tls_key):
            raise ValueError("Configure both LAN TLS certificate and key")
        if not self.tls_cert and not self.allow_http:
            raise ValueError("Configure LAN TLS or explicitly opt in to cleartext with allow_http = true")
        for path in (self.tls_cert, self.tls_key):
            if path and not Path(path).expanduser().is_absolute():
                raise ValueError("LAN TLS paths must be absolute")
        return self

    def resolve_bind(self):
        return self._checked_ip(resolve_ipv4(self.bind, self.port))

    def url_for(self, bind_ip, actual_port=None):
        if actual_port is not None and actual_port != self.port:
            raise ValueError("LAN listener is not bound to the configured port")
        return f"{'https' if self.tls_cert else 'http'}://{self._checked_ip(bind_ip)}:{self.port}"

    @property
    def url(self):
        return self.url_for(self.resolve_bind())


class Agent(Strict):
    executable: str = "opencode"
    config: str | None = None
    context: int = Field(default=32768, ge=1024, le=MAX_CONTEXT_TOKENS)
    output: int = Field(default=8192, ge=1)
    nono: str = "nono"
    profile: str = "harness-opencode"
    read: list[str] = Field(default_factory=list)
    tools: dict[str, str] = Field(default_factory=dict)
    package_sources: tuple[str, ...] = ()
    lan: AgentLan | None = None

    @field_validator("tools")
    @classmethod
    def approved_tools(cls, values):
        from .project_tools import TOOL_NAMES
        if not set(values) <= TOOL_NAMES or any(not Path(p).expanduser().is_absolute() for p in values.values()):
            raise ValueError("Agent tools require known aliases and absolute owner-approved executable paths")
        return values

    @field_validator("package_sources")
    @classmethod
    def approved_package_sources(cls, values):
        from .project_tools import PACKAGE_SOURCES
        if not set(values) <= PACKAGE_SOURCES or len(values) != len(set(values)):
            raise ValueError("Supported public package sources: npm, pypi (no duplicates)")
        return values

    @field_validator("config")
    @classmethod
    def config_path(cls, value):
        if value is not None and not Path(value).expanduser().is_absolute():
            raise ValueError("agent.config must be an absolute path")
        return value


class WorkspaceConfig(Strict):
    root: str
    primary: str
    write: list[str] = Field(default_factory=list)
    read: list[str] = Field(default_factory=list)

    @field_validator("root")
    @classmethod
    def absolute_root(cls, value):
        if not Path(value).expanduser().is_absolute():
            raise ValueError("workspace.root must be an absolute path")
        return value


class SemanticNavigation(Strict):
    installation: str
    executable: str
    executable_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    clangd: str
    clangd_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    clangd_root: str | None = None
    clangd_tree_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    version: str = Field(min_length=1, max_length=100)
    config: str
    dependency_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    require_compilation_database: bool = True
    prepare_project: bool = False
    timeout: int = Field(default=120, ge=10, le=300)

    @model_validator(mode="after")
    def clangd_bundle(self):
        if bool(self.clangd_root) != bool(self.clangd_tree_sha256):
            raise ValueError("Managed clangd requires a root and complete tree digest")
        if self.clangd_root and (not Path(self.clangd_root).is_absolute() or not Path(self.clangd).is_relative_to(Path(self.clangd_root))):
            raise ValueError("Managed clangd must be in its explicit absolute installation root")
        return self

    @field_validator("installation", "executable", "clangd", "config")
    @classmethod
    def absolute_path(cls, value):
        path = Path(value).expanduser()
        if not path.is_absolute():
            raise ValueError("Code intelligence paths must be absolute")
        return str(path)


from .session_memory import SessionMemorySpec


class Intelligence(Strict):
    # Explicit opt-in; disabled installations do not expose any new MCP.
    auto_index: bool = False
    watch_files: bool = True
    task_context: bool = False
    code_graph: bool = False
    public_research: bool = False
    learning: bool = False
    refresh_interval_seconds: int = Field(default=0, ge=0, le=3600)
    semantic_navigation: SemanticNavigation | None = None
    session_memory: SessionMemorySpec | None = None
    lifecycle: Lifecycle = Field(default_factory=Lifecycle)

    @model_validator(mode="after")
    def lifecycle_capabilities(self):
        if self.lifecycle.enabled:
            self.auto_index = True
            self.task_context = True
            self.refresh_interval_seconds = self.refresh_interval_seconds or 60
            if self.lifecycle.learn_on_exit:
                self.learning = True
            if self.lifecycle.research:
                self.public_research = True
        return self


class WorkerConfig(Strict):
    server: Server
    inference: Inference = Field(default_factory=Inference)
    embedding: Embedding = Field(default_factory=Embedding)
    monitoring: Monitoring = Field(default_factory=Monitoring)
    agent: Agent
    workspaces: dict[str, WorkspaceConfig] = Field(default_factory=dict)
    intelligence: Intelligence = Field(default_factory=Intelligence)
    # Internal deployment projection. None is the legacy migration/test shape.
    local_services: list[str] | None = None
    deployment_host: str | None = None
    privileged_socket: str | None = None

    def manages(self, name):
        return self.local_services is None or name in self.local_services

    @model_validator(mode="after")
    def validate_ports(self):
        research = self.intelligence.lifecycle.research
        if research and research.live and (not self.intelligence.lifecycle.enabled or not self.server.intelligence):
            raise ValueError("Live research requires the enabled lifecycle and intelligence gateway")
        if self.server.intelligence:
            # Explicit opt-in to scoped gateway retrieval also prepares the
            # approved checkout index at agent startup, without a second flag.
            self.intelligence.auto_index = True
        validate_context(self.agent.context, self.agent.output, self.inference.context_limit)
        urls = [self.inference.url] if self.manages("strata") else []
        if self.embedding.enabled and self.manages("embedding"):
            urls.append(self.embedding.url)
        urls.extend(e.url for name, e in (("node-exporter", self.monitoring.node), ("gpu-exporter", self.monitoring.gpu))
                    if e.enabled and self.manages(name))
        ports = [urlsplit(u).port or (443 if u.startswith("https:") else 80) for u in urls]
        if len(ports) != len(set(ports)):
            raise ValueError("Worker service ports must be distinct")
        return self


def load_config(path=None, *, skip_tools=()):
    from .deployment_model import load_topology, local_host
    topology, path = load_topology(path or os.getenv("HARNESS_CONFIG") or default_config())
    host = local_host(topology)
    if "agent" not in topology.placement or topology.placement["agent"].host != host:
        raise ValueError("Run agent/intelligence commands on the placed agent host")
    return topology.worker_config(host, skip_tools=skip_tools), path


def load_legacy_config(path):
    path = Path(path).expanduser().resolve()
    with path.open("rb") as file:
        return WorkerConfig.model_validate(tomllib.load(file))
