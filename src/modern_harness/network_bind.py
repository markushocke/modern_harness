"""Pure bind selectors and explicit owner-side IPv4 resolution."""
import ipaddress
import re
import socket


PRIVATE_NETWORKS = tuple(ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))


def private_ipv4(value, *, allow_loopback=True):
    address = ipaddress.IPv4Address(value)
    if not ((allow_loopback and address.is_loopback) or any(address in net for net in PRIVATE_NETWORKS)):
        raise ValueError("Bind must be loopback or a specific RFC1918 IPv4 address, not public or wildcard")
    return str(address)


def bind_selector(value):
    """Validate a literal or DNS selector without making a DNS query."""
    if value.casefold() == "localhost":
        return "127.0.0.1"
    try:
        return private_ipv4(value)
    except ipaddress.AddressValueError:
        pass
    labels = value.removesuffix(".").split(".")
    if (len(value) > 254 or value.replace(".", "").isdecimal() or not all(
            re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", label)
            for label in labels)):
        raise ValueError("Bind must be an IPv4 address or a DNS hostname")
    return value


def loopback_selector(value):
    try:
        return value.casefold() == "localhost" or ipaddress.IPv4Address(value).is_loopback
    except ipaddress.AddressValueError:
        return False


def resolve_ipv4(selector, port=0):
    """Resolve DNS exactly once; a DNS bind must be a non-loopback private IP."""
    selector = bind_selector(selector)
    try:
        return private_ipv4(selector)
    except ipaddress.AddressValueError:
        pass
    try:
        addresses = {entry[4][0] for entry in socket.getaddrinfo(
            selector, port, socket.AF_INET, socket.SOCK_STREAM)}
    except OSError as exc:
        raise ValueError(f"Cannot resolve bind hostname {selector}: {exc}") from exc
    if len(addresses) != 1:
        raise ValueError(f"Bind hostname {selector} must resolve to exactly one IPv4 address; use an explicit bind if ambiguous")
    try:
        return private_ipv4(next(iter(addresses)), allow_loopback=False)
    except ValueError as exc:
        raise ValueError(f"Bind hostname {selector} must resolve to a non-loopback RFC1918 IPv4 address; check DNS or use an explicit bind") from exc


def local_ipv4_addresses():
    """Enumerate actual configured interfaces (not DNS or a route guess)."""
    # Host-only dependency: importing worker/sandbox configuration never
    # enumerates interfaces.
    try:
        import psutil
    except ImportError as exc:
        raise ValueError("Install the updated Harness package on this host (psutil is required)") from exc
    try:
        interfaces = psutil.net_if_addrs()
    except (OSError, psutil.Error) as exc:
        raise ValueError(f"Cannot enumerate local IPv4 interfaces: {exc}") from exc
    return {entry.address for entries in interfaces.values()
            for entry in entries if entry.family == socket.AF_INET}


def require_local_ipv4(value, addresses=None):
    if value not in (local_ipv4_addresses() if addresses is None else addresses):
        raise ValueError(f"Bind IPv4 {value} is not assigned to a local interface; check host identity, DNS or explicit bind")
