"""Explicit synthetic network for deployment render/runtime tests."""
import socket

import pytest


@pytest.fixture
def deployment_network(monkeypatch):
    from modern_harness import deployment_model, network_bind
    mapping = {
        "compute.example.internal": "192.168.10.10",
        "storage.example.internal": "192.168.10.20",
        "local.example.internal": "192.168.10.10",
    }
    def lookup(host, port, family, kind):
        assert host in mapping, f"Unexpected DNS lookup: {host}"
        return [(family, kind, 6, "", (mapping[host], port))]
    monkeypatch.setattr(network_bind.socket, "getaddrinfo", lookup)
    monkeypatch.setattr(deployment_model, "local_ipv4_addresses",
                        lambda: set(mapping.values()) | {"127.0.0.1"})
    return mapping
