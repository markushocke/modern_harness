"""Checkout-scoped adapter for compiler-produced SCIP occurrences and relationships.

No independent graph parser, compiler invocation or network access at runtime.
A snapshot captured before an operator's SCIP build must still match on import
and query. Local symbols remain document-scoped; references are not call edges.
"""
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path, PurePosixPath
import sqlite3
import subprocess
import tempfile
import os

from filelock import FileLock

from .repository import cache_dir, identity

NAME = "code_dependency_graph"
TOOLS = {"graph_status", "find_symbols", "symbol_locations", "symbol_relationships"}
MAX_FILES = 50_000
MAX_BYTES = 512 * 1024 * 1024
MAX_INDEX = 128 * 1024 * 1024
MAX_ROWS = 1_000_000


def tracked(root):
    raw = subprocess.check_output(["git", "-C", str(root), "ls-files", "-z"], timeout=30)
    return sorted(set(os.fsdecode(p) for p in raw.split(b"\0") if p))


def snapshot(selection, *, cache=None):
    """Fingerprint all tracked approved files and the root compilation databases.

    External toolchain/header inputs and transient edits restored during indexing
    are outside this bounded manifest; produce indexes from a quiescent tree.
    """
    digest = hashlib.sha256()
    total = count = 0
    roots = tuple(c.root for c in selection.checkouts)
    for checkout in selection.checkouts:
        root = checkout.root
        files = set(tracked(root))
        db = root / "compile_commands.json"
        if db.exists() or db.is_symlink():
            files.add("compile_commands.json")
        digest.update(json.dumps([checkout.name, str(root)], ensure_ascii=True).encode())
        for relative in sorted(files):
            path = root / relative
            actual = path.resolve()
            if not any(actual.is_relative_to(r) for r in roots):
                raise ValueError(f"Tracked path or compilation database leaves approved checkout: {relative}")
            count += 1
            if count > MAX_FILES:
                raise ValueError("Graph snapshot file budget exceeded")
            if path.is_symlink():
                # Include target identity and contents of an approved regular target.
                digest.update(json.dumps([relative, "link", os.readlink(path)], ensure_ascii=True).encode())
            if not path.exists():
                digest.update(json.dumps([relative, "missing"]).encode())
                continue
            if path.is_dir() and not path.is_symlink():
                # Gitlinks require explicit enrollment as a source to avoid implicit submodule grants.
                raise ValueError(f"Graph snapshot cannot cover submodule/directory: {relative}")
            if not path.is_file():
                raise ValueError(f"Graph snapshot requires regular files: {relative}")
            size = path.stat().st_size
            total += size
            if total > MAX_BYTES:
                raise ValueError("Graph snapshot byte budget exceeded")
            with path.open("rb") as stream:
                file_digest = hashlib.file_digest(stream, "sha256").hexdigest()
            digest.update(json.dumps([relative, size, file_digest], ensure_ascii=True).encode())
    repo = identity(selection.cwd, (Path(cache) / "index.json") if cache else None)
    return {"repository_id": repo["repository_id"], "primary": selection.primary,
            "snapshot": digest.hexdigest(), "files": count, "bytes": total,
            "compilation_database": (selection.cwd / "compile_commands.json").is_file()}


def db_path(selection, cache=None):
    folder = Path(cache or cache_dir())
    repo = identity(selection.cwd, folder / "index.json")
    target = folder / "scip" / (repo["repository_id"] + ".sqlite3")
    return target


def read_json(path, limit):
    path = Path(path)
    if path.stat().st_size > limit:
        raise ValueError("SCIP input exceeds size limit")
    return json.loads(path.read_text())


def either(obj, snake, camel, default=None):
    if snake in obj and camel in obj and obj[snake] != obj[camel]:
        raise ValueError(f"Conflicting SCIP field: {snake}")
    return obj.get(snake, obj.get(camel, default))


def checked_path(value, selection, files):
    if not isinstance(value, str) or not value or len(value) > 2048 or "\\" in value:
        raise ValueError("Invalid SCIP document path")
    path = PurePosixPath(value)
    actual = selection.cwd / value
    if path.is_absolute() or ".." in path.parts or path.as_posix() != value or value not in files:
        raise ValueError(f"SCIP document is not a tracked primary-checkout file: {value}")
    if actual.is_symlink() or not actual.is_file() or not actual.resolve().is_relative_to(selection.cwd):
        raise ValueError("SCIP document leaves approved primary checkout")
    return value


def symbol(value):
    if not isinstance(value, str) or not value or len(value) > 4096:
        raise ValueError("Invalid SCIP symbol")
    return value


def symbol_scope(value, path):
    return path if value.startswith("local ") else ""


def rows_for(document, path):
    for occurrence in document.get("occurrences", []):
        sym = occurrence.get("symbol")
        if not sym:
            continue  # syntax-only occurrence
        sym = symbol(sym)
        r = occurrence.get("range")
        if not isinstance(r, list) or len(r) not in (3, 4) or any(type(v) is not int or v < 0 for v in r):
            raise ValueError("Invalid SCIP occurrence range")
        start_line, start_col = r[:2]
        end_line, end_col = (start_line, r[2]) if len(r) == 3 else r[2:]
        if (end_line, end_col) < (start_line, start_col):
            raise ValueError("Invalid SCIP occurrence end")
        roles = either(occurrence, "symbol_roles", "symbolRoles", 0)
        if type(roles) is not int or roles < 0:
            raise ValueError("Invalid SCIP symbol role bitset")
        yield (sym, symbol_scope(sym, path), path, start_line + 1, start_col, end_line + 1, end_col, roles)


def relationships_for(document, path):
    for info in document.get("symbols", []):
        source = symbol(info["symbol"])
        for relation in info.get("relationships", []):
            target = symbol(relation["symbol"])
            flags = []
            for snake, camel in (("is_reference", "isReference"), ("is_implementation", "isImplementation"),
                                 ("is_type_definition", "isTypeDefinition"), ("is_definition", "isDefinition")):
                if either(relation, snake, camel, False) is True:
                    flags.append(snake[3:])
            if flags:
                yield (source, symbol_scope(source, path), target, symbol_scope(target, path), ",".join(flags))


def open_read(path):
    if not path.is_file():
        raise ValueError("No SCIP graph imported for this checkout")
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    return closing(db)


def metadata(db):
    row = db.execute("SELECT value FROM metadata WHERE key='snapshot'").fetchone()
    if row is None:
        raise ValueError("Invalid SCIP cache")
    return json.loads(row[0])


def import_graph(selection, index_file, snapshot_file, *, cache=None, build_pin=None):
    expected = read_json(snapshot_file, 64_000)
    actual = snapshot(selection, cache=cache)
    if expected != actual:
        raise ValueError("Checkout/build inputs changed since graph snapshot; rebuild SCIP index")
    data = read_json(index_file, MAX_INDEX)
    if not isinstance(data, dict) or not isinstance(data.get("documents"), list) or not data["documents"]:
        raise ValueError("Expected SCIP JSON with nonempty documents")
    producer = either(data.get("metadata", {}), "tool_info", "toolInfo", {})
    if not isinstance(producer, dict) or not producer.get("name"):
        raise ValueError("SCIP index must provide producer metadata")
    files = set(tracked(selection.cwd))
    target = db_path(selection, cache)
    target.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    with FileLock(str(target) + ".lock", timeout=60):
        fd, tmp_name = tempfile.mkstemp(prefix=".scip-", dir=target.parent)
        os.close(fd)
        temp = Path(tmp_name)
        try:
            count = edges = 0
            seen = set()
            with closing(sqlite3.connect(temp)) as db, db:
                db.executescript("""
                    CREATE TABLE metadata(key TEXT PRIMARY KEY, value TEXT NOT NULL);
                    CREATE TABLE occurrence(symbol TEXT, scope TEXT, path TEXT, line INT, col INT,
                        end_line INT, end_col INT, roles INT);
                    CREATE INDEX occ_symbol ON occurrence(symbol,scope);
                    CREATE TABLE relationship(symbol TEXT, scope TEXT, target TEXT, target_scope TEXT, flags TEXT);
                    CREATE INDEX rel_symbol ON relationship(symbol,scope);
                    CREATE INDEX rel_target ON relationship(target,target_scope);
                """)
                for document in data["documents"]:
                    path = checked_path(either(document, "relative_path", "relativePath"), selection, files)
                    if path in seen:
                        raise ValueError("Duplicate SCIP document")
                    seen.add(path)
                    for row in rows_for(document, path):
                        count += 1
                        if count + edges > MAX_ROWS:
                            raise ValueError("SCIP row budget exceeded")
                        db.execute("INSERT INTO occurrence VALUES (?,?,?,?,?,?,?,?)", row)
                    for row in relationships_for(document, path):
                        edges += 1
                        if count + edges > MAX_ROWS:
                            raise ValueError("SCIP row budget exceeded")
                        db.execute("INSERT INTO relationship VALUES (?,?,?,?,?)", row)
                if not count:
                    raise ValueError("SCIP index contains no symbol occurrences")
                if snapshot(selection, cache=cache) != expected:
                    raise ValueError("Checkout changed during graph import")
                result = {"inputs": actual, "producer": {"name": str(producer["name"])[:200],
                          "version": str(producer.get("version", ""))[:200]}, "documents": len(seen),
                          "occurrences": count, "relationships": edges,
                          "imported_at": datetime.now(timezone.utc).isoformat(), "build_pin": build_pin}
                db.execute("INSERT INTO metadata VALUES ('snapshot',?)", (json.dumps(result),))
            os.replace(temp, target)
            return result
        finally:
            temp.unlink(missing_ok=True)


class Graph:
    def __init__(self, selection, cache=None):
        self.selection = selection
        self.cache = cache
        self.path = db_path(selection, cache)

    def status(self):
        if not self.path.exists():
            return {"status": "missing", "repository": self.selection.primary}
        with open_read(self.path) as db:
            meta = metadata(db)
        fresh = snapshot(self.selection, cache=self.cache) == meta["inputs"]
        return {"status": "current" if fresh else "stale", **meta}

    def query(self, sql, params, limit):
        if not 1 <= limit <= 100:
            raise ValueError("Graph result limit must be 1..100")
        with open_read(self.path) as db:
            meta = metadata(db)
            if snapshot(self.selection, cache=self.cache) != meta["inputs"]:
                raise ValueError("SCIP graph is stale; rebuild and reimport")
            return [dict(row) for row in db.execute(sql, (*params, limit)).fetchall()]

    def context(self, query, max_chars=3000):
        """Bounded compiler-index hints for explicit identifiers, one freshness gate.

        SCIP encodings differ across producers; a matching identifier segment
        is a candidate, not an asserted identity or a call edge.
        """
        from .context_policy import explicit_symbols
        identifiers = explicit_symbols(query)
        result = {"status": "not_requested", "items": [], "truncated": False}
        if not identifiers:
            return result
        if not self.path.exists():
            return {**result, "status": "missing"}
        with open_read(self.path) as db:
            meta = metadata(db)
            before = snapshot(self.selection, cache=self.cache)
            if before != meta["inputs"]:
                return {**result, "status": "stale"}
            result["status"] = "current"
            seen = set()
            for identifier in identifiers:
                leaf = identifier.split("::")[-1]
                matches = db.execute("SELECT DISTINCT symbol,scope FROM occurrence "
                    "WHERE instr(symbol,?)>0 ORDER BY symbol,scope LIMIT 3", (leaf,)).fetchall()
                for match in matches:
                    sym, scope = match["symbol"], match["scope"]
                    if (sym, scope) in seen:
                        continue
                    seen.add((sym, scope))
                    locations = [dict(row) for row in db.execute(
                        "SELECT path,line,col,roles FROM occurrence WHERE symbol=? AND scope=? "
                        "ORDER BY (roles & 1) DESC,path,line,col LIMIT 3", (sym, scope))]
                    relations = [dict(row) for row in db.execute(
                        "SELECT DISTINCT * FROM relationship WHERE (symbol=? AND scope=?) OR (target=? AND target_scope=?) "
                        "ORDER BY symbol,target LIMIT 2", (sym, scope, sym, scope))]
                    item = {"identifier": identifier, "symbol": sym, "scope": scope,
                            "locations": locations, "relationships": relations,
                            "match": "candidate SCIP symbol spelling; verify live"}
                    if len(json.dumps({**result, "items": [*result["items"], item]}, ensure_ascii=False)) > max_chars - 20:
                        result["truncated"] = True
                    else:
                        result["items"].append(item)
            if snapshot(self.selection, cache=self.cache) != before:
                return {"status": "stale", "items": [], "truncated": False}
        return result

    def find(self, query, limit=20):
        if not query.strip() or len(query) > 512:
            raise ValueError("Invalid symbol query")
        return self.query("SELECT DISTINCT symbol,scope FROM occurrence WHERE instr(symbol,?)>0 ORDER BY symbol,scope LIMIT ?",
                          (query,), limit)

    def locations(self, sym, scope="", limit=30):
        symbol(sym)
        if sym.startswith("local ") and not scope:
            raise ValueError("Local symbols require document scope")
        rows = self.query("SELECT * FROM occurrence WHERE symbol=? AND scope=? ORDER BY (roles & 1) DESC,path,line,col LIMIT ?",
                          (sym, scope), limit)
        return [{**row, "definition": bool(row["roles"] & 1)} for row in rows]

    def relationships(self, sym, scope="", limit=30):
        symbol(sym)
        if sym.startswith("local ") and not scope:
            raise ValueError("Local symbols require document scope")
        return self.query("SELECT DISTINCT * FROM relationship WHERE (symbol=? AND scope=?) OR (target=? AND target_scope=?) ORDER BY symbol,target LIMIT ?",
                          (sym, scope, sym, scope), limit)


def build_mcp(graph):
    from .tool_telemetry import observed_mcp
    mcp = observed_mcp("mcp_graph",NAME, instructions="Read-only imported SCIP symbols and relationships in the primary checkout. Verify live source. References are not call edges.")
    @mcp.tool()
    def graph_status() -> dict:
        return graph.status()
    @mcp.tool()
    def find_symbols(query: str, limit: int = 20) -> list[dict]:
        return graph.find(query, limit)
    @mcp.tool()
    def symbol_locations(symbol: str, scope: str = "", limit: int = 30) -> list[dict]:
        """Get definitions and references with 1-based lines, 0-based SCIP columns. Pass document scope for local symbols."""
        return graph.locations(symbol, scope, limit)
    @mcp.tool()
    def symbol_relationships(symbol: str, scope: str = "", limit: int = 30) -> list[dict]:
        """Compiler-reported SCIP relationships, not an inferred call graph."""
        return graph.relationships(symbol, scope, limit)
    return mcp


def run():
    from .workspaces import decode
    graph = Graph(decode(os.getenv("HARNESS_WORKSPACE"), Path.cwd()))
    build_mcp(graph).run(transport="stdio")
