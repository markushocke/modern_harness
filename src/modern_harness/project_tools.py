"""Owner-approved executables, not arbitrary package or project supplied paths."""
import os
from pathlib import Path
import stat

# Fixed executable aliases; callers cannot shadow the shell, env, nono or
# Harness itself. A toolchain is descriptive, not a command execution broker.
TOOL_NAMES = frozenset("node nodejs npm npx python python3 pip pip3 uv git cmake ctest ninja make gcc g++ clang clang++ clangd rustc cargo go java javac chromium google-chrome ffmpeg ffprobe tar unzip rg jq".split())
PACKAGE_SOURCES = frozenset(("npm", "pypi"))


def resolve_tools(tools):
    result = {}
    for name, value in tools.items():
        if name not in TOOL_NAMES or not Path(value).expanduser().is_absolute():
            raise ValueError("Invalid owner-approved tool alias or executable path")
        path = Path(value).expanduser().resolve(strict=True)
        mode = path.stat().st_mode
        if not stat.S_ISREG(mode) or not os.access(path, os.X_OK) or mode & (stat.S_ISUID | stat.S_ISGID | 0o022):
            raise ValueError(f"Tool {name} must resolve to a regular owner-controlled executable")
        result[name] = path
    return result


def tool_shims(config_dir, tools):
    """The owner creates read-only-to-agent aliases in the ephemeral config."""
    resolved = resolve_tools(tools)
    if not resolved:
        return None, ()
    directory = Path(config_dir) / "toolchain"
    directory.mkdir(mode=0o700, exist_ok=True)
    if directory.is_symlink() or directory.resolve() != directory:
        raise ValueError("Unsafe toolchain directory")
    for name, path in resolved.items():
        alias = directory / name
        if alias.is_symlink():
            if alias.resolve(strict=True) != path:
                raise ValueError("Unexpected toolchain alias")
        elif alias.exists():
            raise ValueError("Unexpected file in trusted toolchain")
        else:
            alias.symlink_to(path)
    return directory, tuple(sorted(set(resolved.values())))
