"""One durable visibility journal for serialized Qdrant source replacements.

The journal is colocated with the Knowledge SQLite volume. Staging points have
unique generations. A committed journal row is the atomic visibility boundary;
cleanup can be interrupted/retried without exposing mixed generations.
"""
from contextlib import contextmanager, closing
from pathlib import Path
import os
import sqlite3

from qdrant_client import models


class SourceJournal:
    def __init__(self, path=None, *, ephemeral=False):
        self.path = Path(path or Path(os.getenv("MEMORY_DB", "/data/memory.db")).with_suffix(".source-journal.db"))
        self.local = sqlite3.connect(":memory:", check_same_thread=False) if ephemeral else None

    @contextmanager
    def connect(self):
        def prepare(db):
            db.execute("PRAGMA synchronous=FULL")
            db.execute("""CREATE TABLE IF NOT EXISTS replacements(
                collection TEXT NOT NULL, repository TEXT NOT NULL, source TEXT NOT NULL,
                generation TEXT NOT NULL, phase TEXT NOT NULL CHECK(phase IN ('staging','committed')),
                PRIMARY KEY(collection,repository,source))""")
        if self.local is not None:
            with self.local as db:
                prepare(db)
                yield db
        else:
            with closing(sqlite3.connect(self.path, timeout=30)) as db, db:
                prepare(db)
                yield db

    def rows(self, collection, repository=None, source=None):
        clauses, params = ["collection=?"], [collection]
        for column, value in (("repository", repository), ("source", source)):
            if value is not None:
                clauses.append(column + "=?")
                params.append(value)
        with self.connect() as db:
            return db.execute("SELECT repository,source,generation,phase FROM replacements WHERE " +
                              " AND ".join(clauses), params).fetchall()

    def begin(self, collection, repo, source, generation):
        with self.connect() as db:
            db.execute("INSERT INTO replacements VALUES(?,?,?,?, 'staging')", (collection, repo, source, generation))

    def commit(self, collection, repo, source, generation):
        with self.connect() as db:
            row = db.execute("UPDATE replacements SET phase='committed' WHERE collection=? AND repository=? "
                             "AND source=? AND generation=? AND phase='staging'", (collection, repo, source, generation))
            if row.rowcount != 1:
                raise RuntimeError("Source transaction lost its staging row")

    def forget(self, collection, repo, source, generation):
        with self.connect() as db:
            db.execute("DELETE FROM replacements WHERE collection=? AND repository=? AND source=? AND generation=?",
                       (collection, repo, source, generation))


def generation_filter(generation):
    return models.FieldCondition(key="_generation", match=models.MatchValue(value=generation))


def invisible(source_filter, repo, source, generation, phase):
    scope = source_filter(source, repo).must
    pin = generation_filter(generation)
    if phase == "staging":
        return models.Filter(must=[*scope, pin])
    return models.Filter(must=scope, must_not=[pin])
