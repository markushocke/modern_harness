"""Load operator-owned credentials on the host without sourcing shell code."""
import os
from pathlib import Path
import stat
import getpass
import warnings

from .worker_config import default_config, load_config, server_urls

FILES = {"HARNESS_API_KEY": "api.key", "INFERENCE_API_KEY": "inference.key", "HARNESS_RESEARCH_KEY": "research.key",
         "HARNESS_GATEWAY_ADMIN_KEY": "gateway-admin.key"}


def key_path(name):
    return default_config().parent / FILES[name]


def load_key(name, *, required=True):
    if os.environ.get(name):
        return
    path = key_path(name)
    try:
        # Refuse symlinks, special files and group/world-readable credentials.
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)) as file:
            st = os.fstat(file.fileno())
            if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
                raise ValueError(f"{path} must be a private regular file owned by the current user (chmod 600)")
            key = file.read().strip()
    except FileNotFoundError:
        if required:
            raise ValueError(f"Set {name} or run harness worker set-key" + (" --inference" if name == "INFERENCE_API_KEY" else " --research" if name == "HARNESS_RESEARCH_KEY" else " --gateway" if name == "HARNESS_GATEWAY_ADMIN_KEY" else "")) from None
        return
    if not key or any(c.isspace() for c in key):
        raise ValueError(f"Invalid credential in {path}")
    os.environ[name] = key


def save_key(name):
    path = key_path(name)
    if path.exists() or path.is_symlink():
        raise ValueError(f"{path} already exists; edit securely or remove before replacing")
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        try:
            key = getpass.getpass(f"{name}: ").strip()
        except getpass.GetPassWarning as exc:
            raise ValueError("Run set-key from an interactive terminal") from exc
    if not key or any(c.isspace() for c in key):
        raise ValueError("Expected a non-empty key without whitespace")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), "w") as file:
        file.write(key + "\n")
    print(f"Saved {name} to {path} (0600)")


def configure_client():
    # Managed MCP processes already have both URL and key in their environment;
    # never require or grant access to the host credential file from nono.
    load_key("HARNESS_API_KEY")
    if os.getenv("HARNESS_GATEWAY_URL") and os.getenv("HARNESS_URL"):
        return
    path = Path(os.getenv("HARNESS_WORKER_CONFIG", str(default_config()))).expanduser()
    if path.exists() or os.getenv("HARNESS_WORKER_CONFIG"):
        cfg, _ = load_config(path)
        gateway, knowledge = cfg.server.gateway, cfg.server.knowledge
    elif os.getenv("HARNESS_SERVER_HOST"):
        gateway, knowledge = server_urls(os.environ["HARNESS_SERVER_HOST"])
    else:
        gateway, knowledge = server_urls("127.0.0.1")
    if not os.getenv("HARNESS_GATEWAY_URL"):
        os.environ["HARNESS_GATEWAY_URL"] = gateway
    if not os.getenv("HARNESS_URL"):
        os.environ["HARNESS_URL"] = knowledge
