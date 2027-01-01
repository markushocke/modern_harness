"""Resolve operator-approved checkout groups; never grant their common parent."""
import base64
from dataclasses import dataclass
import json
from pathlib import Path
import re
import subprocess


def repository_root(workspace: Path) -> Path:
    result = subprocess.run(
        ["git", "-C", str(workspace), "rev-parse", "--show-toplevel"],
        capture_output=True, text=True,
    )
    if result.returncode:
        raise ValueError(f"Expected an approved Git repository: {workspace}")
    return Path(result.stdout.strip()).resolve()


def valid_name(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*", value) or value in (".", ".."):
        raise ValueError("Repository/workspace names must be single directory names")
    return value


@dataclass(frozen=True)
class Checkout:
    name: str
    root: Path
    access: str


@dataclass(frozen=True)
class Selection:
    primary: str
    checkouts: tuple[Checkout, ...]
    plain: bool = False

    @property
    def cwd(self):
        return self.get().root

    def get(self, name=None):
        for checkout in self.checkouts:
            if checkout.name == (self.primary if name is None else name):
                return checkout
        raise ValueError(f"Repository is not approved in this workspace: {name}")

    @property
    def writable(self):
        return tuple(c.root for c in self.checkouts if c.access == "write")

    @property
    def readonly(self):
        return tuple(c.root for c in self.checkouts if c.access == "read")

    def as_dict(self):
        result = {"primary": self.primary, "repositories": [
            {"name": c.name, "root": str(c.root), "access": c.access}
            for c in self.checkouts]}
        if self.plain:
            result["plain"] = True
        return result

    def encode(self):
        # Safe for OpenCode's environment substitution inside JSON strings.
        return base64.urlsafe_b64encode(json.dumps(self.as_dict()).encode()).decode("ascii")


def validate_selection(primary, checkouts, *, plain=False):
    if not checkouts:
        raise ValueError("Workspace requires at least one approved Git checkout")
    names = set()
    roots = set()
    for c in checkouts:
        valid_name(c.name)
        if c.access not in ("read", "write") or c.name in names:
            raise ValueError("Duplicate repository name or invalid access")
        if (not c.root.is_absolute() or c.root.resolve() != c.root or not c.root.is_dir()
                or (not plain and repository_root(c.root) != c.root)):
            raise ValueError(f"Repository must be a canonical Git checkout root: {c.root}")
        if any(c.root.is_relative_to(r) or r.is_relative_to(c.root) for r in roots):
            raise ValueError("Workspace checkout roots must not overlap")
        names.add(c.name)
        roots.add(c.root)
    selection = Selection(primary, tuple(checkouts), plain)
    selection.get()  # require an approved primary
    return selection


def single(project):
    root = repository_root(Path(project).expanduser().resolve())
    name = root.name if re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*", root.name) else "current"
    return validate_selection(name, [Checkout(name, root, "write")])


def resolve(cfg, project=None, workspace=None, repository=None):
    if workspace is None:
        if repository is not None:
            raise ValueError("--repository requires --workspace")
        return single(project or ".")
    if project is not None:
        raise ValueError("Choose a project path or --workspace, not both")
    valid_name(workspace)
    if workspace not in cfg.workspaces:
        raise ValueError(f"Unknown workspace: {workspace}")
    spec = cfg.workspaces[workspace]
    base = Path(spec.root).expanduser().resolve(strict=True)
    checkouts = []
    for access, names in (("write", spec.write), ("read", spec.read)):
        for name in names:
            valid_name(name)
            path = base / name
            # A sibling symlink must not silently expand the host grant to another root.
            if path.resolve(strict=True) != path:
                raise ValueError(f"Workspace checkout must not be a symlink: {path}")
            checkouts.append(Checkout(name, path, access))
    return validate_selection(repository or spec.primary, checkouts)


def decode(value, cwd):
    if not value:
        return single(cwd)
    data = json.loads(base64.b64decode(value, altchars=b"-_", validate=True))
    if not isinstance(data, dict) or set(data) not in ({"primary", "repositories"}, {"primary", "repositories", "plain"}):
        raise ValueError("Invalid managed workspace")
    checkouts = [Checkout(item["name"], Path(item["root"]), item["access"])
                 for item in data["repositories"]]
    plain = data.get("plain") is True
    selected = validate_selection(data["primary"], checkouts, plain=plain)
    if (Path(cwd).resolve() if plain else repository_root(Path(cwd))) != selected.cwd:
        raise ValueError("Knowledge MCP must start in the selected workspace primary")
    return selected
