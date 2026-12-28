"""One persistent embedding cache for explicit preparation and offline serving."""
import os
from itertools import chain
from pathlib import Path
import shutil
import stat
import sys
import tempfile

from filelock import FileLock


def cache_path(configured=None):
    if configured is None:
        return Path.home() / ".local/share/modern-harness/embedding"
    path = Path(configured).expanduser()
    if not path.is_absolute() or any(c in str(path) for c in ("\0", "\n", "\r", "$")):
        raise ValueError("Embedding cache_dir must be an absolute path (or ~/...)")
    return path


def validate_cache_setting(value):
    if value is not None:
        if not isinstance(value, str):
            raise ValueError("Embedding cache_dir must be a path")
        cache_path(value)
    return value


def _owned_tree(root):
    # FastEmbed/Hugging Face snapshots can contain relative links into blobs.
    # Reject foreign owners, special files, and links escaping the cache.
    for path in chain((root,), root.rglob("*")):
        st = path.lstat()
        if st.st_uid != os.getuid():
            return False
        if stat.S_ISLNK(st.st_mode):
            if path == root or Path(os.readlink(path)).is_absolute():
                return False
            try:
                if not path.resolve().is_relative_to(root):
                    return False
            except (OSError, RuntimeError):
                return False
        elif not (stat.S_ISDIR(st.st_mode) or stat.S_ISREG(st.st_mode)) or st.st_mode & 0o022:
            return False
    return True


def prepare_cache(configured=None, *, legacy=None):
    """Reuse a trusted legacy cache once, atomically, without deleting it."""
    requested = cache_path(configured)
    if requested.is_symlink():
        raise ValueError("Embedding cache_dir must not be a symlink")
    dest = requested.resolve()
    dest.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    with FileLock(str(dest) + ".lock", timeout=600):
        if dest.exists():
            st = dest.lstat()
            if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o022:
                raise ValueError("Embedding cache_dir must be an owner-controlled directory")
            if any(dest.iterdir()):
                print("Embedding cache: reusing persistent files", file=sys.stderr)
                return dest
        legacy = Path(legacy or os.getenv("FASTEMBED_CACHE_PATH") or Path(tempfile.gettempdir()) / "fastembed_cache").expanduser()
        if legacy.is_dir() and not legacy.is_symlink():
            legacy = legacy.resolve()
            if legacy != dest and not dest.is_relative_to(legacy) and not legacy.is_relative_to(dest) and _owned_tree(legacy):
                with tempfile.TemporaryDirectory(prefix=".embedding-migrate-", dir=dest.parent) as tmp:
                    staged = Path(tmp) / "cache"
                    shutil.copytree(legacy, staged, symlinks=True)
                    staged.chmod(0o700)
                    os.replace(staged, dest)
                print("Embedding cache: imported legacy files; original retained", file=sys.stderr)
                return dest
        dest.mkdir(mode=0o700, exist_ok=True)
        print("Embedding cache: no reusable legacy cache; preparing missing files", file=sys.stderr)
    return dest
