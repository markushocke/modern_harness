"""Explicit notes, separate from indexed repository content."""
import sqlite3
from contextlib import contextmanager, closing
from datetime import datetime, timezone
from threading import RLock
from .project_namespace import memory_path

LOCK = RLock()


@contextmanager
def memory_db():
    with LOCK, closing(sqlite3.connect(memory_path())) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS memory(id INTEGER PRIMARY KEY, scope TEXT NOT NULL, note TEXT NOT NULL)")
        if "created_at" not in {row[1] for row in db.execute("PRAGMA table_info(memory)")}:
            db.execute("ALTER TABLE memory ADD COLUMN created_at TEXT")
        yield db


def search_notes(scope=None, query="", offset=0, limit=20):
    sql = "WHERE (instr(lower(note), lower(?)) > 0 OR ? = '')"
    params = [query, query]
    if scope is not None:
        sql += " AND scope=?"
        params.append(scope)
    with memory_db() as db:
        total = db.execute("SELECT COUNT(*) FROM memory " + sql, params).fetchone()[0]
        rows = db.execute("SELECT id,scope,note,created_at FROM memory " + sql +
                          " ORDER BY id DESC LIMIT ? OFFSET ?", (*params, limit, offset))
        return {"total": total, "offset": offset, "items": [
            {"id": r[0], "scope": r[1], "note": r[2], "created_at": r[3]} for r in rows]}


def save_note(scope, note):
    with memory_db() as db:
        return {"id": db.execute("INSERT INTO memory(scope,note,created_at) VALUES (?,?,?)",
                                 (scope, note, datetime.now(timezone.utc).isoformat())).lastrowid}


def forget_note(note_id):
    with memory_db() as db:
        return {"deleted": db.execute("DELETE FROM memory WHERE id=?", (note_id,)).rowcount}


def note_counts(scope=None):
    with memory_db() as db:
        query = "SELECT scope, COUNT(*) FROM memory"
        rows = db.execute(query + (" WHERE scope=?" if scope is not None else "") +
                          " GROUP BY scope", (scope,) if scope is not None else ())
        return dict(rows)
