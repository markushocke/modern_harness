"""Explicit source ingestion with bounded, syntax-aware fragments."""
import hashlib
from pathlib import Path
import subprocess
from .contracts import Fragment

SUFFIXES = {".md", ".txt", ".rst", ".cpp", ".cc", ".cxx", ".hpp", ".h", ".c", ".py", ".cmake", ".json", ".yaml", ".yml", ".pdf"}
CODE = {".cpp", ".cc", ".cxx", ".hpp", ".h", ".c", ".py"}
BOUNDARIES = {"function_definition", "class_definition", "class_specifier", "struct_specifier", "namespace_definition", "template_declaration", "decorated_definition", "enum_specifier"}

def boundaries(text, suffix):
    if suffix not in CODE:
        return set()
    from tree_sitter import Language, Parser
    if suffix == ".py":
        import tree_sitter_python as grammar
    else:
        import tree_sitter_cpp as grammar
    tree = Parser(Language(grammar.language())).parse(text.encode("utf-8"))
    if tree.root_node.has_error:
        return set()
    rows = set()
    stack = [tree.root_node]
    while stack:
        node = stack.pop()
        if node.type in BOUNDARIES:
            rows.add(node.start_point.row)
        stack.extend(node.named_children)
    return rows

def chunks(source, text, lines=60, syntax_rows=None, max_chars=1800):
    rows = text.splitlines()
    starts = set(syntax_rows or ())
    i = 0
    while i < len(rows):
        end = min(i + lines, len(rows))
        for j in range(i + 1, end):
            if j in starts:
                end = j
                break
        block = "\n".join(rows[i:end])
        for offset in range(0, len(block), max_chars):
            part = block[offset:offset + max_chars]
            if part.strip():
                yield Fragment(source=source, text=part, line=i + 1 + block[:offset].count("\n"), offset=offset)
        i = end

def snapshots(root):
    root = Path(root).resolve()
    if (root / ".git").exists():
        paths = [root / p for p in subprocess.check_output(["git", "-C", str(root), "ls-files", "-z"], text=True).split("\0") if p]
    else:
        paths = root.rglob("*")
    for path in paths:
        if path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(root):
            continue
        if any(p.startswith(".") or p.lower() in {"build", "node_modules", "data", "secrets", "credentials"} for p in path.relative_to(root).parts):
            continue
        # Local agent configuration may contain inline API credentials.
        if path.name.lower() in {"opencode.json", "opencode.jsonc"}:
            continue
        if path.suffix.lower() not in SUFFIXES or path.stat().st_size > 5_000_000:
            continue
        if path.suffix.lower() == ".pdf":
            import pymupdf
            with pymupdf.open(path) as doc:
                text = "\n".join(p.get_text() for p in doc)
        else:
            text = path.read_text(errors="replace")
        source = str(path)
        # Version the chunking policy so existing clients re-index after upgrade.
        digest = hashlib.sha256(("v2:" + text).encode()).hexdigest()
        yield source, digest, text


def fragments(source, text):
    return list(chunks(source, text, syntax_rows=boundaries(text, Path(source).suffix.lower())))


def documents(root):
    for source, digest, text in snapshots(root):
        yield source, digest, fragments(source, text)
