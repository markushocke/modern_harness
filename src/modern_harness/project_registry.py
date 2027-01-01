"""Owner-local project registry; project identity is not derived from checkout paths.

The registry and operation lease are outside the agent's grants. All destructive
changes require the project lock and exact generation, and never touch sources.
"""
from contextlib import contextmanager
from pathlib import Path
import os
import stat
import tempfile
import uuid
import json
from hashlib import sha256
from typing import Literal

from filelock import FileLock, Timeout
from pydantic import BaseModel, ConfigDict, Field

from .project_namespace import ProjectGeneration
from .project_capabilities import Capabilities
from .iteration_checks import CheckPolicy
from .worker_services import state_dir as deployment_state
from .workspaces import Checkout, Selection, validate_selection, valid_name


class Resource(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    name: str
    root: str
    access: Literal["read", "write"] = "write"


class Project(ProjectGeneration):
    name: str
    resources: tuple[Resource, ...] = Field(min_length=1, max_length=8)
    primary: str
    state: Literal["stopped","starting","running","stopping","failed","resetting","deleting"] = "stopped"
    port: int | None = Field(default=None, ge=1024, le=65535)
    configuration_revision: str | None = None
    capabilities: Capabilities = Field(default_factory=Capabilities)
    checks: CheckPolicy = Field(default_factory=CheckPolicy)

    def selection(self):
        return validate_selection(self.primary, [Checkout(r.name, Path(r.root), r.access)
                            for r in self.resources], plain=True)

    @property
    def scope(self):
        return ProjectGeneration(project_id=self.project_id, generation=self.generation)


def overlaps(a, b):
    return a.is_relative_to(b) or b.is_relative_to(a)


def private_directory(path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError("Project registry/state requires private owner-only directories")
    return path


def atomic_json(path, data):
    fd, temporary = tempfile.mkstemp(prefix=".project-", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as file:
            json.dump(data, file, sort_keys=True, indent=2)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        Path(temporary).unlink(missing_ok=True)


class Registry:
    def __init__(self, root=None):
        self.root = private_directory(Path(root or (deployment_state().parent / "projects-v1")).absolute())
        self.path = self.root / "registry.json"
        self.guard = FileLock(str(self.root / "registry.lock"))

    @contextmanager
    def transaction(self):
        with self.guard.acquire(timeout=10):
            if self.path.is_symlink():
                raise ValueError("Unsafe registry symlink")
            raw = json.loads(self.path.read_text()) if self.path.exists() else {}
            data = {n: Project.model_validate(v) for n, v in raw.items()}
            yield data
            atomic_json(self.path, {n: v.model_dump(mode="json") for n, v in data.items()})

    def list(self):
        with self.transaction() as data:
            return tuple(data.values())

    def get(self, name=None, *, cwd=None):
        projects = self.list()
        if name is None:
            current = Path(cwd or Path.cwd()).resolve()
            found = [p for p in projects if any(current.is_relative_to(Path(r.root)) for r in p.resources)]
            if len(found) != 1:
                raise ValueError("Specify a project name; current directory is not unambiguously registered")
            return found[0]
        for project in projects:
            if project.name == name:
                return project
        raise ValueError("Unknown project: " + name)

    def create(self, name, root, *, reads=(), writes=(), port=None):
        valid_name(name)
        if len(name) > 64:
            raise ValueError("Project name too long")
        resources = [Resource(name="main", root=str(Path(root).expanduser().resolve(strict=True)))]
        for access, paths in (("read", reads), ("write", writes)):
            for path in paths:
                canonical = Path(path).expanduser().resolve(strict=True)
                resources.append(Resource(name=valid_name(canonical.name), root=str(canonical), access=access))
        project = Project(name=name, project_id=uuid.uuid4(), generation=1, resources=tuple(resources),
                          primary="main", port=port)
        selection = project.selection()
        for resource in selection.checkouts:
            if overlaps(resource.root, self.root) or overlaps(resource.root, deployment_state().resolve()):
                raise ValueError("Project source must not overlap trusted state")
            # Refuse the home/root or broad parent containing credentials.
            if Path.home().resolve().is_relative_to(resource.root):
                raise ValueError("Project must select a narrow source directory")
        with self.transaction() as data:
            if name in data:
                raise ValueError("Project already exists")
            for other in data.values():
                for a in project.resources:
                    for b in other.resources:
                        if "write" in (a.access, b.access) and overlaps(Path(a.root), Path(b.root)):
                            raise ValueError("Project resources overlap an existing writable grant")
                if port is not None and port == other.port:
                    raise ValueError("LAN port reserved by another project")
            data[name] = project
        return project

    def update(self, expected, **changes):
        with self.transaction() as data:
            if data.get(expected.name) != expected:
                raise ValueError("Project state changed; reload before operating")
            updated = Project.model_validate({**expected.model_dump(), **changes})
            if updated.port is not None and any(p.name != updated.name and p.port == updated.port for p in data.values()):
                raise ValueError("LAN port reserved by another project")
            data[expected.name] = updated
        return updated

    def remove(self, expected):
        with self.transaction() as data:
            if data.get(expected.name) != expected:
                raise ValueError("Project state changed; reload before deleting")
            del data[expected.name]

    def project_dir(self, project):
        return private_directory(self.root / project.project_id.hex)

    def generation_dir(self, project):
        return self.project_dir(project) / ("generation-" + str(project.generation))

    @contextmanager
    def lease(self, project):
        lock = FileLock(str(self.project_dir(project) / "operation.lock"), timeout=0)
        try:
            lock.acquire()
        except Timeout:
            raise ValueError("Project operation already active; stop or wait") from None
        try:
            if self.get(project.name) != project:
                raise ValueError("Project changed while waiting for operation")
            yield
        finally:
            lock.release()

    def busy(self, project):
        try:
            with FileLock(str(self.project_dir(project) / "operation.lock"), timeout=0):
                return False
        except Timeout:
            return True


def revision(cfg, project):
    return sha256(json.dumps({"worker": cfg.model_dump(mode="json"),
                              "resources": [r.model_dump() for r in project.resources],
                              "port": project.port, "capabilities": project.capabilities.model_dump(),
                              "checks": project.checks.model_dump(mode="json")}, sort_keys=True).encode()).hexdigest()
