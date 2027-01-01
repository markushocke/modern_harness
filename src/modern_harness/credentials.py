"""Load operator-owned credentials on the host without sourcing shell code."""
import os
from pathlib import Path
import stat
import secrets
import getpass
import warnings

from .worker_config import default_config, load_config, server_urls

FILES = {"HARNESS_API_KEY": "api.key", "INFERENCE_API_KEY": "inference.key", "VISION_API_KEY": "vision.key", "HARNESS_RESEARCH_KEY": "research.key",
         "HARNESS_GATEWAY_ADMIN_KEY": "gateway-admin.key", "HARNESS_PROJECT_ADMIN_KEY": "project-admin.key", "HARNESS_REVIEW_KEY": "review.key",
         "GRAFANA_PASSWORD": "grafana.key", "QDRANT_API_KEY": "qdrant.key"}


def key_path(name):
    return default_config().parent / FILES[name]


def _read_private_key(path):
    # Refuse symlinks, special files and group/world-readable credentials.
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)) as file:
        st = os.fstat(file.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
            raise ValueError(f"{path} must be a private regular file owned by the current user (chmod 600)")
        key = file.read().strip()
    if not key or any(c.isspace() for c in key):
        raise ValueError(f"Invalid credential in {path}")
    return key


def load_key(name, *, required=True):
    if os.environ.get(name):
        return
    try:
        os.environ[name] = _read_private_key(key_path(name))
    except FileNotFoundError:
        if required:
            raise ValueError(f"Set {name} or run harness key set --help") from None


# Generated service-local keys never become operator/API credentials.
GENERATED_KEYS = {"SEARXNG_SECRET": "searxng.key"}


def generated_key(state, name):
    """Called under the deployment lifecycle lock; stable across generations."""
    path = state / GENERATED_KEYS[name]
    try:
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), "w") as file:
            file.write(secrets.token_hex(32) + "\n")
    except FileExistsError:
        pass
    return _read_private_key(path)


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
    path = Path(os.getenv("HARNESS_CONFIG", str(default_config()))).expanduser()
    if path.exists() or os.getenv("HARNESS_CONFIG"):
        from .deployment_model import load_topology
        t, _ = load_topology(path)
        gateway, knowledge = t.url("gateway") + "/v1", t.url("knowledge")
    else:
        gateway, knowledge = server_urls("127.0.0.1")
    if not os.getenv("HARNESS_GATEWAY_URL"):
        os.environ["HARNESS_GATEWAY_URL"] = gateway
    if not os.getenv("HARNESS_URL"):
        os.environ["HARNESS_URL"] = knowledge


def import_env(file, names):
    """Import selected literal credentials only, without eval, shell, or overwrite."""
    selected = set(names)
    values = {}
    for raw in Path(file).expanduser().read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        name, sep, value = line.partition("=")
        if not sep or name.strip() not in selected:
            continue
        name, value = name.strip(), value.strip()
        if name in values:
            raise ValueError(f"Duplicate credential: {name}")
        # Support literal single/double quoted values; no quote escapes,
        # interpolation, command substitution, trailing inline comments.
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if not value or any(c.isspace() or c in chr(0) + "$" + chr(96) + chr(39) + chr(34) for c in value):
            raise ValueError(f"Not a literal non-empty credential: {name}")
        values[name] = value
    missing = selected - values.keys()
    if missing:
        raise ValueError("Missing selected keys: " + ", ".join(sorted(missing)))
    for name in values:
        path = key_path(name)
        if path.exists() or path.is_symlink():
            raise ValueError(f"{path} already exists; no credentials overwritten")
    for name, value in values.items():
        path = key_path(name)
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), "w") as f:
            f.write(value + "\n")
    return {"imported": sorted(values)}
