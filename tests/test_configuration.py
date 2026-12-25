import os
from pathlib import Path
import shutil
import stat
import subprocess

import pytest

from modern_harness import credentials
from modern_harness.worker_config import WorkerConfig


def test_server_host_defaults_and_explicit_override(monkeypatch):
    monkeypatch.delenv("HARNESS_SERVER_HOST", raising=False)
    value = {"server": {"host": "nas.local"}, "agent": {}}
    cfg = WorkerConfig.model_validate(value)
    assert cfg.server.gateway == "http://nas.local:4000/v1"
    assert cfg.server.knowledge == "http://nas.local:8001"
    monkeypatch.setenv("HARNESS_SERVER_HOST", "nas2.local")
    cfg = WorkerConfig.model_validate(value)
    assert cfg.server.gateway == "http://nas2.local:4000/v1"
    cfg = WorkerConfig.model_validate({"server": {"host": "nas.local", "gateway": "https://gateway.local/v1"}, "agent": {}})
    assert cfg.server.gateway == "https://gateway.local/v1"
    assert cfg.server.knowledge == "http://nas2.local:8001"
    monkeypatch.setenv("HARNESS_SERVER_HOST", "http://nas.local:1234")
    with pytest.raises(ValueError, match="DNS name or IPv4"):
        WorkerConfig.model_validate(value)


def test_private_key_file_and_client_defaults(monkeypatch, tmp_path):
    path = tmp_path / "worker.toml"
    path.write_text('[server]\nhost="nas.local"\n[agent]\n')
    monkeypatch.setattr(credentials, "default_config", lambda: path)
    for name in ("HARNESS_API_KEY", "HARNESS_URL", "HARNESS_GATEWAY_URL", "HARNESS_WORKER_CONFIG", "HARNESS_SERVER_HOST"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(credentials.getpass, "getpass", lambda _: "secret")
    credentials.save_key("HARNESS_API_KEY")
    key = tmp_path / "api.key"
    assert stat.S_IMODE(key.stat().st_mode) == 0o600
    with pytest.raises(ValueError, match="already exists"):
        credentials.save_key("HARNESS_API_KEY")
    # Track values that configure_client creates via os.environ directly.
    for name in ("HARNESS_API_KEY", "HARNESS_URL", "HARNESS_GATEWAY_URL"):
        monkeypatch.setenv(name, "")
    credentials.configure_client()
    assert os.environ["HARNESS_API_KEY"] == "secret"
    assert os.environ["HARNESS_URL"] == "http://nas.local:8001"
    assert os.environ["HARNESS_GATEWAY_URL"] == "http://nas.local:4000/v1"
    monkeypatch.setenv("HARNESS_API_KEY", "override")
    credentials.load_key("HARNESS_API_KEY")
    assert os.environ["HARNESS_API_KEY"] == "override"
    monkeypatch.delenv("HARNESS_API_KEY")
    key.chmod(0o644)
    with pytest.raises(ValueError, match="private regular file"):
        credentials.load_key("HARNESS_API_KEY")


def test_init_env_does_not_overwrite(tmp_path):
    script = Path(__file__).parents[1] / "deployments/server/init-env.sh"
    target = tmp_path / "deployments/server/init-env.sh"
    target.parent.mkdir(parents=True)
    shutil.copy(script, target)
    run = ["sh", str(target), "compute.local", "model-id", "192.168.1.25"]
    env = dict(os.environ, INFERENCE_API_KEY="existing-backend-key")
    subprocess.run(run, check=True, env=env)
    output = tmp_path / ".env"
    value = output.read_text()
    settings = dict(line.split("=", 1) for line in value.splitlines())
    assert stat.S_IMODE(output.stat().st_mode) == 0o600
    assert settings["HARNESS_WORKER_HOST"] == "compute.local"
    assert settings["HARNESS_SERVER_HOST"] == "host.docker.internal"
    assert settings["INFERENCE_MODEL"] == "model-id"
    assert settings["INFERENCE_API_KEY"] == "existing-backend-key"
    assert settings["GATEWAY_CONFIG"] == "./config/litellm.single.yaml"
    assert len(settings["HARNESS_API_KEY"]) == 64
    assert len(settings["HARNESS_GATEWAY_ADMIN_KEY"]) == 64
    assert len({settings["HARNESS_API_KEY"], settings["GRAFANA_PASSWORD"],
                settings["HARNESS_GATEWAY_ADMIN_KEY"]}) == 3
    assert subprocess.run(run, env=env).returncode != 0
    assert output.read_text() == value


def test_render_custom_monitoring_config():
    script = Path(__file__).parents[1] / "config/render-prometheus.sh"
    template = (
        'targets: ["__HARNESS_WORKER_HOST__:9100", "__HARNESS_SERVER_HOST__:9100"]\n'
        'replacement: "__HARNESS_SERVER_HOST__:9116"\n'
        'metrics_path: __HARNESS_INFERENCE_METRICS_PATH__\n'
    )
    env = dict(os.environ, HARNESS_WORKER_HOST="compute.local",
               HARNESS_SERVER_HOST="nas.local",
               HARNESS_INFERENCE_METRICS_PATH="/metrics/prometheus")
    run = ["sh", str(script), "--render-only"]
    result = subprocess.run(run, input=template, text=True, capture_output=True, check=True, env=env)
    assert result.stdout == (
        'targets: ["compute.local:9100", "nas.local:9100"]\n'
        'replacement: "nas.local:9116"\n'
        'metrics_path: /metrics/prometheus\n'
    )
    env["HARNESS_SERVER_HOST"] = "nas:9116"
    assert subprocess.run(run, input=template, text=True, capture_output=True, env=env).returncode != 0
