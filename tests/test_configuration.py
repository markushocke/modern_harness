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
    value = {"server": {"host": "storage.example.internal"}, "agent": {}}
    cfg = WorkerConfig.model_validate(value)
    assert cfg.server.gateway == "http://storage.example.internal:4000/v1"
    assert cfg.server.knowledge == "http://storage.example.internal:8001"
    monkeypatch.setenv("HARNESS_SERVER_HOST", "storage2.example.internal")
    cfg = WorkerConfig.model_validate(value)
    assert cfg.server.gateway == "http://storage2.example.internal:4000/v1"
    cfg = WorkerConfig.model_validate({"server": {"host": "storage.example.internal", "gateway": "https://gateway.example.internal/v1"}, "agent": {}})
    assert cfg.server.gateway == "https://gateway.example.internal/v1"
    assert cfg.server.knowledge == "http://storage2.example.internal:8001"
    monkeypatch.setenv("HARNESS_SERVER_HOST", "http://storage.example.internal:1234")
    with pytest.raises(ValueError, match="DNS name or IPv4"):
        WorkerConfig.model_validate(value)


def test_private_key_file_and_client_defaults(monkeypatch, tmp_path):
    path = tmp_path / "harness.toml"
    path.write_text('[hosts.nas]\naddress="storage.example.internal"\n[placement.gateway]\nhost="nas"\nruntime="external"\nurl="http://storage.example.internal:4000"\n[placement.knowledge]\nhost="nas"\nruntime="external"\nurl="http://storage.example.internal:8001"\n')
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
    assert os.environ["HARNESS_URL"] == "http://storage.example.internal:8001"
    assert os.environ["HARNESS_GATEWAY_URL"] == "http://storage.example.internal:4000/v1"
    monkeypatch.setenv("HARNESS_API_KEY", "override")
    credentials.load_key("HARNESS_API_KEY")
    assert os.environ["HARNESS_API_KEY"] == "override"
    monkeypatch.delenv("HARNESS_API_KEY")
    key.chmod(0o644)
    with pytest.raises(ValueError, match="private regular file"):
        credentials.load_key("HARNESS_API_KEY")

