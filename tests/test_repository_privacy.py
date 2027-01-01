"""Conservative repository hygiene, not a complete secret/DLP scanner.

Report locations and categories only, never the matched private value.
The check also includes non-ignored untracked files during local development.
"""
import ipaddress
from pathlib import Path
import re
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]
# Generic patterns only: never put actual owner names, paths, or networks in
# guard rules. Portable home references (~, Path.home(), XDG) are allowed.
PRIVATE_PATH = re.compile(
    r"(?<![\w/])/(?:home|Users|mnt|media|volume\d+|var/services/homes|workspace)/"
    r"[A-Za-z0-9_.-]+(?:/[^\s\"'`,;)]*)?"
    r"|(?i:[A-Z]:[\\/]+(?:Users|Documents and Settings)[\\/]+[^\s\"']+)"
)
PRIVATE_HOST = re.compile(
    r"""(?i)(?:https?://|ssh://|["']|@)([\w-]+(?:\.[\w-]+)*\.(?:local|lan|home|internal|fritz\.box))(?=[:/\s"'?,;]|$)"""
)
IPV4 = re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])")
RFC1918 = tuple(ipaddress.ip_network(v) for v in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
# Necessary synthetic RFC1918 fixtures for testing private bind validation.
# These subnets are examples, not discovered/actual deployment networks.
FIXTURES = tuple(ipaddress.ip_network(v) for v in ("192.168.10.0/24", "192.168.11.0/24"))
CREDENTIAL_SUFFIXES = {".key", ".pem", ".p12", ".pfx"}


def findings(path, line):
    if PRIVATE_PATH.search(line):
        yield "personal or machine-specific absolute path"
    for host in PRIVATE_HOST.findall(line):
        if not host.lower().endswith(".example.internal"):
            yield "non-example private DNS name"
    fixture_file = (path.parts[0] in ("tests", "docs", "deployments", ".github")
                    or path.suffix == ".md")
    for value in IPV4.findall(line):
        try:
            address = ipaddress.ip_address(value)
        except ValueError:
            continue  # intentionally malformed addresses in validation tests
        if not any(address in net for net in RFC1918):
            continue
        if value in ("10.0.0.0", "172.16.0.0", "192.168.0.0"):
            continue  # RFC1918 network constants, not host identities
        if fixture_file and any(address in net for net in FIXTURES):
            continue
        yield "private IPv4 address outside synthetic fixtures"


def test_repository_has_no_literal_private_deployment_details():
    if not shutil.which("git") or not (ROOT / ".git").exists():
        pytest.skip("Repository hygiene check requires a Git checkout")
    names = subprocess.check_output(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        cwd=ROOT,
    ).decode().split("\0")
    issues = []
    for name in sorted(set(names) - {""}):
        relative = Path(name)
        file = ROOT / relative
        if relative.suffix.lower() in CREDENTIAL_SUFFIXES:
            issues.append(f"{relative}: credential-like file")
        if not file.is_file() or file.is_symlink():
            continue
        try:
            content = file.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue  # binary artifacts require separate review
        for number, line in enumerate(content.splitlines(), 1):
            issues.extend(f"{relative}:{number}: {reason}" for reason in findings(relative, line))
    assert not issues, "Repository privacy check failed:\n" + "\n".join(issues)


def test_privacy_rules_reject_literals_but_allow_portable_examples():
    source = Path("src/module.py")
    assert list(findings(source, 'path = "' + "/".join(("", "home", "example-user", "project")) + '"'))
    assert list(findings(source, 'url = "http://' + ".".join(("test-device", "local")) + ':4000"'))
    assert list(findings(source, 'address = "' + ".".join(("10", "20", "30", "40")) + '"'))
    assert not list(findings(source, 'path = Path.home() / "project"'))
    assert not list(findings(source, 'url = "https://storage.example.internal"'))
    assert not list(findings(Path("tests/test_bind.py"), 'address = "192.168.10.20"'))
