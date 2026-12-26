"""Reviewable, source-bound candidate lessons in the existing SQLite store.

An approval is a human review status, not proof of a successful test or a model
training update. The API remains single-tenant, like the existing notes API.
"""
from datetime import datetime, timezone
from qdrant_client import models

from .knowledge import LOCK as KNOWLEDGE_LOCK
from .memory import memory_db
from .learning_contracts import Candidate, Evidence, Review, ResolveConflict, ConflictResolution


def now():
    return datetime.now(timezone.utc).isoformat()


def table(db):
    db.execute("""CREATE TABLE IF NOT EXISTS lessons(
        id INTEGER PRIMARY KEY,
        repository_id TEXT NOT NULL,
        collection TEXT NOT NULL,
        record TEXT NOT NULL,
        status TEXT NOT NULL,
        created_at TEXT NOT NULL,
        reviewed_at TEXT
    )""")
    db.execute("CREATE INDEX IF NOT EXISTS lessons_scope ON lessons(repository_id, id)")


def evidence_current(knowledge, candidate):
    knowledge.ensure()
    for evidence in candidate.evidence:
        fields = [knowledge.visible_filter(evidence.source, candidate.repository_id)]
        for key in ("line", "offset", "digest"):
            fields.append(models.FieldCondition(key=key, match=models.MatchValue(value=getattr(evidence, key))))
        if knowledge.db.count(knowledge.collection, count_filter=models.Filter(must=fields), exact=True).count != 1:
            return False
    return True


def propose(knowledge, candidate):
    if candidate.resolution is not None:
        raise ValueError("Conflict resolutions require the independent reviewer endpoint")
    if not candidate.claim.strip():
        raise ValueError("Candidate claim cannot be blank")
    # Keep evidence checks and a single DB transition serialized with source replacement.
    with KNOWLEDGE_LOCK, memory_db() as db:
        if not evidence_current(knowledge, candidate):
            raise ValueError("Evidence not present in the current repository snapshot")
        table(db)
        candidate = candidate.model_copy(update={"evidence": sorted(candidate.evidence,
            key=lambda e: e.identity())})
        record = candidate.model_dump_json(exclude_none=True)
        duplicate = db.execute("SELECT id,status FROM lessons WHERE repository_id=? AND collection=? "
                               "AND record=? AND status!='stale' ORDER BY id DESC LIMIT 1",
                               (candidate.repository_id, knowledge.collection, record)).fetchone()
        if duplicate:
            return {"id": duplicate[0], "status": duplicate[1], "duplicate": True}
        row = db.execute("INSERT INTO lessons(repository_id,collection,record,status,created_at) VALUES (?,?,?,?,?)",
                         (candidate.repository_id, knowledge.collection, record, "pending", now()))
        return {"id": row.lastrowid, "status": "pending"}


def materialize(knowledge, db, row):
    lesson_id, collection, record, status, created_at, reviewed_at = row
    candidate = Candidate.model_validate_json(record)
    if status in ("pending", "approved") and (
        collection != knowledge.collection or not evidence_current(knowledge, candidate)
    ):
        status = "stale"
        db.execute("UPDATE lessons SET status=? WHERE id=?", (status, lesson_id))
    quality = {}
    if candidate.assessment():
        from .research import public_url
        quality = {"evidence_quality": {"sources": len({e.source for e in candidate.evidence}),
            "origins": len({public_url(e.source)[0] for e in candidate.evidence}),
            "distinct_digests": len({e.digest for e in candidate.evidence}),
            **{relation: sum(e.relation == relation for e in candidate.evidence)
               for relation in ("supports", "contradicts", "qualifies")}}}
    return {"id": lesson_id, "collection": collection, **candidate.model_dump(exclude_none=True), **quality,
            **({"assessment": candidate.assessment()} if candidate.assessment() else {}), "status": status,
            "created_at": created_at, "reviewed_at": reviewed_at}


def inventory(knowledge, repository_id=None, offset=0, limit=30):
    with KNOWLEDGE_LOCK, memory_db() as db:
        table(db)
        where = " WHERE repository_id=?" if repository_id else ""
        params = (repository_id,) if repository_id else ()
        total = db.execute("SELECT COUNT(*) FROM lessons" + where, params).fetchone()[0]
        rows = db.execute("SELECT id,collection,record,status,created_at,reviewed_at FROM lessons" + where +
                          " ORDER BY id DESC LIMIT ? OFFSET ?", (*params, limit, offset)).fetchall()
        return {"total": total, "offset": offset, "items": [materialize(knowledge, db, row) for row in rows]}


def get(knowledge, lesson_id):
    with KNOWLEDGE_LOCK, memory_db() as db:
        table(db)
        row = db.execute("SELECT id,collection,record,status,created_at,reviewed_at FROM lessons WHERE id=?",
                         (lesson_id,)).fetchone()
        return materialize(knowledge, db, row) if row else None


def review(knowledge, lesson_id, decision):
    # Return explicit transition results; a stale transition must commit even when approval is refused.
    with KNOWLEDGE_LOCK, memory_db() as db:
        table(db)
        row = db.execute("SELECT id,collection,record,status,created_at,reviewed_at FROM lessons WHERE id=?",
                         (lesson_id,)).fetchone()
        if row is None:
            return None
        item = materialize(knowledge, db, row)
        if item.get("assessment") == "conflicted" and decision == "approved":
            item["transitioned"] = False
            return item
        if item["status"] == "pending" or (item["status"] == "approved" and decision == "rejected"):
            stamp = now()
            db.execute("UPDATE lessons SET status=?, reviewed_at=? WHERE id=?", (decision, stamp, lesson_id))
            item.update(status=decision, reviewed_at=stamp, transitioned=True)
        else:
            item["transitioned"] = False
        return item


def resolve_conflict(knowledge, lesson_id, body):
    """Independently reviewed correction, preserving every original evidence identity.
    The replacement remains pending. Original rejection and insertion are atomic.
    """
    with KNOWLEDGE_LOCK, memory_db() as db:
        table(db)
        row = db.execute("SELECT id,collection,record,status,created_at,reviewed_at FROM lessons WHERE id=?",
                         (lesson_id,)).fetchone()
        if row is None:
            return None
        original = materialize(knowledge, db, row)
        if original["status"] != "pending" or original.get("assessment") != "conflicted":
            return {"transitioned": False, "status": original["status"]}
        previous = Candidate.model_validate_json(row[2])
        if (not body.claim.strip() or body.claim.strip() == previous.claim.strip()
                or not body.rationale.strip()
                or {e.identity() for e in body.evidence} != {e.identity() for e in previous.evidence}):
            raise ValueError("Revise the claim and preserve all original evidence with explicit relations")
        candidate = Candidate(repository_id=previous.repository_id, kind="fact", claim=body.claim,
            model="operator-resolution", evidence=sorted(body.evidence, key=lambda e: e.identity()),
            resolution=ConflictResolution(previous_id=lesson_id, rationale=body.rationale))
        if candidate.assessment() == "conflicted" or not evidence_current(knowledge, candidate):
            raise ValueError("Resolution must address contradictions and bind current evidence")
        result = db.execute("INSERT INTO lessons(repository_id,collection,record,status,created_at) VALUES (?,?,?,?,?)",
            (candidate.repository_id, knowledge.collection, candidate.model_dump_json(exclude_none=True), "pending", now()))
        db.execute("UPDATE lessons SET status='rejected',reviewed_at=? WHERE id=?", (now(), lesson_id))
        return {"id": result.lastrowid, "status": "pending", "previous_id": lesson_id, "transitioned": True}


def approved(knowledge, repository_id, query="", limit=10, *, ranked=False):
    """Only operator-approved, currently evidence-bound claims in this checkout."""
    with KNOWLEDGE_LOCK, memory_db() as db:
        table(db)
        # Retrieval uses literal claim terms, not SQL syntax. Search historical
        # candidates before the bounded freshness check, not just the latest N.
        if ranked:
            from .context_policy import terms
            words = sorted(terms(query), key=lambda word: (-len(word), word))[:16]
            if not words:
                return {"items": [], "scope": repository_id, "examined_at_most": 100}
            score = " + ".join("CASE WHEN instr(lower(json_extract(record,'$.claim')),?)>0 THEN 1 ELSE 0 END" for _ in words)
            rows = db.execute("SELECT id,collection,record,status,created_at,reviewed_at FROM lessons "
                "WHERE repository_id=? AND status='approved' AND (" + score + ")>0 "
                "ORDER BY (" + score + ") DESC,id DESC LIMIT 100",
                (repository_id, *words, *words)).fetchall()
        else:
            rows = db.execute("SELECT id,collection,record,status,created_at,reviewed_at FROM lessons "
                              "WHERE repository_id=? AND status='approved' AND instr(lower(record),lower(?))>0 "
                              "ORDER BY id DESC LIMIT 100", (repository_id, query)).fetchall()
        items = []
        for row in rows:
            item = materialize(knowledge, db, row)
            if item["status"] == "approved":
                items.append(item)
                if len(items) >= limit:
                    break
        return {"items": items, "scope": repository_id, "examined_at_most": 100}
