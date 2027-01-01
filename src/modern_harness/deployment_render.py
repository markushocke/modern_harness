"""Render host-local Compose projects from the service graph, without secrets."""
from dataclasses import dataclass
import json
from pathlib import Path
import shutil
from urllib.parse import urlsplit

import yaml
from .deployment_model import SERVICES, METRICS, VOLUME_TARGETS, resolve_local_bindings
from .network_bind import private_ipv4
from .context_limits import context_ceiling

IMAGES = {"routing": "ghcr.io/berriai/litellm:main-stable",
          "qdrant": "qdrant/qdrant:v1.14.1",
          "prometheus": "prom/prometheus:v3.4.0", "grafana": "grafana/grafana:12.0.0",
          "webui": "ghcr.io/open-webui/open-webui:main", "phoenix": "arizephoenix/phoenix:latest",
          "searxng": "docker.io/searxng/searxng:latest"}
OWN_IMAGE = "modern-harness:local"
BUILT = {"gateway", "knowledge", "research"}


@dataclass
class Rendered:
    group: str
    project: str
    compose: dict
    required_keys: set[str]
    optional_keys: set[str]


def _write_yaml(path, data):
    path.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True))
    path.chmod(0o600 if path.name.startswith("compose") else 0o644)


def _mount(source, target, *, volume=False):
    return {"type": "volume" if volume else "bind", "source": str(source), "target": target,
            **({} if volume else {"read_only": True, "bind": {"create_host_path": False}})}


def _health(path, port, *, python="python"):
    # Own images and LiteLLM contain Python. No curl/wget assumption on
    # vendor Qdrant/Prometheus/Grafana images; those get container state only.
    return {"test": ["CMD", python, "-c",
                     f"import urllib.request; urllib.request.urlopen('http://127.0.0.1:{port}{path}',timeout=3).close()"],
            "interval": "5s", "timeout": "4s", "retries": 30, "start_period": "10s"}


def _source_path(source, rel):
    path = (Path(source) / rel).resolve()
    if not path.exists():
        raise ValueError(f"Missing Harness checkout asset: {rel}")
    return path


def render(topology, host, folder, source=None, *, bindings=None):
    if host not in topology.hosts:
        raise ValueError(f"Unknown host: {host}")
    folder = Path(folder).resolve()
    if "$" in str(folder):
        raise ValueError("Deployment output path must not contain Compose interpolation")
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    names = [n for n in topology.order() if topology.placement[n].host == host and topology.runtime(n) == "compose"]
    if bindings is None:
        bindings = resolve_local_bindings(topology, host, names, verify_local=False)
    if any(n in BUILT or n == "grafana" for n in names):
        if source is None:
            raise ValueError("Local Compose services need a Harness checkout: host.source or deploy apply --source")
        source = Path(source).expanduser().resolve()
        if "$" in str(source):
            raise ValueError("Source path must not contain Compose interpolation")
        for rel in ("Dockerfile", "pyproject.toml", "src/modern_harness"):
            _source_path(source, rel)
    projects = []
    for group in ("core", "research"):
        members = [n for n in names if SERVICES[n].group == group]
        if not members:
            continue
        project = topology.deployment.project + ("-research" if group == "research" else "")
        services, volumes, secrets = {}, {}, {}
        required, optional = set(), set()
        def key(name, *, needed=True):
            (required if needed else optional).add(name)
            return "${" + name + ":-}"  # validate only on apply, not on status/stop
        for n in members:
            d = SERVICES[n]
            svc = {"restart": "unless-stopped"}
            env = {}
            mounts = []
            if n in BUILT:
                svc.update(image=OWN_IMAGE, build={"context": str(source), "dockerfile": "Dockerfile"})
            else:
                svc["image"] = IMAGES[n]
            if topology.published(n):
                svc["ports"] = [{"host_ip": private_ipv4(bindings[n]), "published": str(topology.port(n)),
                                 "target": d.port, "protocol": "tcp"}]
            deps = {SERVICES[dep].container: {"condition": "service_healthy" if dep in BUILT or dep in ("routing", "searxng")
                                             else "service_started"}
                    for dep in topology.dependencies(n) if dep in members}
            if deps:
                svc["depends_on"] = deps
            if topology.volume(n):
                v = d.volume
                volumes[v] = {"name": topology.volume(n)}
                if topology.placement[n].existing_volume:
                    volumes[v]["external"] = True
                target = VOLUME_TARGETS[n]
                mounts.append(_mount(v, target, volume=True))
            if n == "routing":
                config = {
                    "model_list": [
                        {"model_name": alias, "litellm_params": {
                            "model": "openai/" + model, "api_base": topology.url("inference", n) + "/v1",
                            "api_key": "os.environ/INFERENCE_API_KEY"}}
                        for alias, model in topology.coding_aliases().items()
                    ] + [{"model_name": "embedding", "litellm_params": {
                        "model": "openai/" + topology.embedding.model,
                        "api_base": topology.url("embedding", n) + "/v1", "api_key": "local"}}],
                    "general_settings": {"master_key": "os.environ/HARNESS_API_KEY"},
                    "router_settings": {"timeout": topology.inference.request_timeout_seconds, "num_retries": 0}
                }
                if topology.vision:
                    config["model_list"].append({"model_name":topology.vision.alias,"litellm_params":{
                        "model":"openai/"+topology.vision.model_id,"api_base":topology.url("vision",n)+"/v1",
                        "api_key":"os.environ/VISION_API_KEY"}})
                path = folder / "litellm.yaml"
                _write_yaml(path, config)
                mounts.append(_mount(path, "/app/config.yaml"))
                env = {"HARNESS_API_KEY": key("HARNESS_API_KEY"), "INFERENCE_API_KEY": key("INFERENCE_API_KEY")}
                if topology.vision:
                    env["VISION_API_KEY"]=key("VISION_API_KEY")
                svc["command"] = ["--config", "/app/config.yaml", "--port", str(d.port)]
                svc["healthcheck"] = _health(d.health, d.port)
            elif n == "gateway":
                env = {"HARNESS_API_KEY": key("HARNESS_API_KEY"),
                       "HARNESS_GATEWAY_ADMIN_KEY": key("HARNESS_GATEWAY_ADMIN_KEY") if topology.gateway.intelligence else "",
                       "HARNESS_INTELLIGENCE_MODELS": ",".join(topology.aliases()),
                       "HARNESS_UPSTREAM_URL": topology.url("routing", n),
                       "HARNESS_KNOWLEDGE_URL": topology.url("knowledge", n),
                       "HARNESS_CONTEXT_LIMIT": str(context_ceiling(topology.inference.context_limit)),
                       "HARNESS_REQUEST_LIMIT_BYTES": str(topology.gateway.request_limit_bytes),
                       "HARNESS_INFERENCE_TIMEOUT_SECONDS": str(topology.inference.request_timeout_seconds)}
                if topology.gateway.tokenizers:
                    from .tokenizer_budget import verified_file
                    artifacts = {}
                    for alias, spec in sorted(topology.gateway.tokenizers.items()):
                        path, _ = verified_file(spec.path, spec.sha256)
                        if "$" in str(path):
                            raise ValueError("Tokenizer mount path must not contain Compose interpolation")
                        target = "/app/context-tokenizers/" + alias + ".json"
                        mounts.append(_mount(path, target))
                        artifacts[alias] = {"path": target, "sha256": spec.sha256}
                    env["HARNESS_CONTEXT_TOKENIZERS"] = json.dumps(artifacts, separators=(",", ":"))
                research = topology.intelligence.lifecycle.research
                if research and research.live:
                    env.update(HARNESS_LIVE_RESEARCH=research.live.model_dump_json(exclude={"retain"}),
                               HARNESS_RESEARCH_URL=topology.url("research", n),
                               HARNESS_RESEARCH_KEY=key("HARNESS_RESEARCH_KEY"))
                svc["command"] = ["uvicorn", "modern_harness.intelligence_gateway:from_env", "--factory",
                                  "--host", "0.0.0.0", "--port", str(d.port), "--no-access-log"]
                svc["healthcheck"] = _health(d.health, d.port)
            elif n == "knowledge":
                env = {"HARNESS_API_KEY": key("HARNESS_API_KEY"),
                       "HARNESS_PROJECT_ADMIN_KEY": key("HARNESS_PROJECT_ADMIN_KEY", needed=False),
                       "HARNESS_REVIEW_KEY": key("HARNESS_REVIEW_KEY", needed=False),
                       "QDRANT_URL": topology.url("qdrant", n), "EMBED_URL": topology.url("embedding", n) + "/v1",
                       "EMBED_MODEL": topology.embedding.model, "EMBED_DIM": str(topology.embedding.dimension)}
                if topology.qdrant_remote():
                    env["QDRANT_API_KEY"] = key("QDRANT_API_KEY")
                    if topology.qdrant.ca_cert:
                        ca = Path(topology.qdrant.ca_cert).expanduser().resolve(strict=True)
                        mounts.append(_mount(ca, "/app/qdrant-ca.pem"))
                        env["QDRANT_CA_CERT"] = "/app/qdrant-ca.pem"
                # Remote MCP still has DNS rebind protection. Only the logical
                # advertised endpoint (not wildcard/browser origins) is added.
                advertised = urlsplit(topology.url(n))
                env["MCP_ALLOWED_HOSTS"] = advertised.netloc
                svc["healthcheck"] = _health(d.health, d.port)
            elif n == "qdrant" and topology.qdrant_remote():
                env = {"QDRANT__SERVICE__API_KEY": key("QDRANT_API_KEY")}
                if topology.qdrant.tls_cert:
                    cert = Path(topology.qdrant.tls_cert).expanduser().resolve(strict=True)
                    private = Path(topology.qdrant.tls_key).expanduser().resolve(strict=True)
                    mounts.extend((_mount(cert, "/qdrant/tls/cert.pem"), _mount(private, "/qdrant/tls/key.pem")))
                    config = folder / "qdrant.yaml"
                    _write_yaml(config, {"service": {"enable_tls": True},
                                         "tls": {"cert": "/qdrant/tls/cert.pem", "key": "/qdrant/tls/key.pem"}})
                    mounts.append(_mount(config, "/qdrant/config/production.yaml"))
            elif n == "prometheus":
                jobs = []
                for metric, default_path in METRICS.items():
                    if metric not in topology.placement:
                        continue
                    target = urlsplit(topology.url(metric, n))
                    job = {"job_name": {"gateway": "intelligence_gateway", "inference": "inference_proxy"}.get(metric, metric),
                           "scheme": target.scheme, "metrics_path": target.path.rstrip("/") + (
                               topology.inference.metrics_path if metric == "inference" else default_path),
                           "static_configs": [{"targets": [target.netloc]}]}
                    if metric == "inference" and topology.inference.metrics_auth:
                        key("INFERENCE_API_KEY")
                        secrets["inference_metrics_key"] = {"environment": "INFERENCE_API_KEY"}
                        svc["secrets"] = ["inference_metrics_key"]
                        job["authorization"] = {"credentials_file": "/run/secrets/inference_metrics_key"}
                    jobs.append(job)
                path = folder / "prometheus.yaml"
                _write_yaml(path, {"global": {"scrape_interval": topology.prometheus.scrape_interval}, "scrape_configs": jobs})
                mounts.append(_mount(path, "/etc/prometheus/prometheus.yml"))
                svc["command"] = ["--config.file=/etc/prometheus/prometheus.yml",
                                  "--storage.tsdb.retention.time=" + topology.prometheus.retention]
            elif n == "grafana":
                env = {"GF_SECURITY_ADMIN_PASSWORD": key("GRAFANA_PASSWORD")}
                provisioning = folder / "grafana"
                (provisioning / "datasources").mkdir(parents=True, exist_ok=True)
                (provisioning / "dashboards").mkdir(parents=True, exist_ok=True)
                _write_yaml(provisioning / "datasources/prometheus.yaml", {"apiVersion": 1, "datasources": [
                    {"name": "Prometheus", "uid": "prometheus", "type": "prometheus", "access": "proxy",
                     "url": topology.url("prometheus", n), "isDefault": True}]})
                _write_yaml(provisioning / "dashboards/default.yaml", {"apiVersion": 1, "providers": [
                    {"name": "Harness", "type": "file", "options": {"path": "/dashboards"}}]})
                # Copy reviewed dashboards to the rendered project; runtime no
                # longer reads mutable files from the user's working checkout.
                dashboards = folder / "dashboards"
                dashboards.mkdir(exist_ok=True)
                for path in _source_path(source, "dashboards").glob("*.json"):
                    json.loads(path.read_text())
                    shutil.copyfile(path, dashboards / path.name)
                    (dashboards / path.name).chmod(0o644)
                mounts.extend((_mount(provisioning, "/etc/grafana/provisioning"), _mount(dashboards, "/dashboards")))
            elif n == "webui":
                env = {"OPENAI_API_BASE_URL": topology.url("gateway", n) + "/v1",
                       "OPENAI_API_KEY": key("HARNESS_API_KEY"), "ENABLE_OLLAMA_API": "false"}
            elif n == "phoenix":
                env = {"PHOENIX_WORKING_DIR": "/data"}
                # OTLP is deliberately not auto-published; no tracing client
                # integration exists yet, and the HTTP service is independent.
            elif n == "searxng":
                # The image owns /etc/searxng and its cache. Use the supported
                # alternate settings path so the entrypoint never chowns our
                # read-only generated config. The secret is injected at apply.
                path = folder / "searxng.yaml"
                _write_yaml(path, {"use_default_settings": True,
                                   "search": {"formats": ["html", "json"]},
                                   "server": {"limiter": False, "public_instance": False}})
                target = "/etc/harness-searxng/settings.yml"
                mounts.append(_mount(path, target))
                env = {"SEARXNG_SETTINGS_PATH": target, "SEARXNG_SECRET": key("SEARXNG_SECRET")}
                svc["healthcheck"] = _health("/healthz", d.port, python="/usr/local/searxng/.venv/bin/python")
            elif n == "research":
                env = {"HARNESS_RESEARCH_KEY": key("HARNESS_RESEARCH_KEY"), "SEARXNG_URL": topology.url("searxng", n)}
                svc.update(command=["uvicorn", "modern_harness.research_service:app", "--host", "0.0.0.0",
                            "--port", str(d.port), "--limit-concurrency", "4", "--no-access-log"],
                           read_only=True, tmpfs=["/tmp:size=16m"], cap_drop=["ALL"],
                           security_opt=["no-new-privileges:true"], healthcheck=_health(d.health, d.port))
            if env:
                svc["environment"] = env
            if mounts:
                svc["volumes"] = mounts
            services[d.container] = svc
        compose = {"name": project, "services": services}
        if volumes:
            compose["volumes"] = volumes
        if secrets:
            compose["secrets"] = secrets
        _write_yaml(folder / ("compose." + group + ".yaml"), compose)
        projects.append(Rendered(group, project, compose, required, optional - required))
    return projects
